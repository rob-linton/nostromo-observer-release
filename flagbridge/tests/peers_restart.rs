//! Durable docks (decision-4 / DoD-3, operator escalation 2026-09-06): the paired-ship
//! store used to be IN-MEMORY ONLY, so every `systemctl restart nostromo-flagbridge`
//! wiped the operator's dock. Now every dock/undock rewrites `<dir>/peers.json` (atomic,
//! 0600) and boot restores it. This drives the REAL `FleetManager` against a fake ship
//! (the p1_server harness shape) and proves:
//!   1. a dock lands in peers.json (0600) with everything needed to replay it;
//!   2. a NEW manager on the same dir (= a restart) restores the ship — it is docked again
//!      with its identity, nickname and roster, without the browser re-posting the code;
//!   3. an undock removes the record (so it does NOT come back on the next boot);
//!   4. a record whose ship is unreachable at boot STAYS in the file (kept for retry) and
//!      an explicit undock of that unreachable ship forgets it.

use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::Duration;

use axum::{
    extract::ws::{Message, WebSocket, WebSocketUpgrade},
    extract::State,
    response::{IntoResponse, Response},
    routing::{get, post},
    Json, Router,
};
use serde_json::{json, Value};

use flagbridge::server::{DockRequest, FleetManager};

const IID: &str = "iid-RIPLEY-01";

#[derive(Clone)]
struct ShipCfg {
    pairs: Arc<AtomicUsize>,
}

async fn ship_ws(State(_cfg): State<ShipCfg>, up: WebSocketUpgrade) -> Response {
    up.on_upgrade(move |mut socket: WebSocket| async move {
        let roster = json!({
            "t": "roster", "broker": "online",
            "identity": { "instance_id": IID, "login": "sample-user", "hostname": "test-host", "callsign": "RIPLEY" },
            "summary": { "generated_at": "2026-09-06T12:00:00+10:00", "plan": { "loaded": true, "name": "Flag Bridge", "state": "IN_FLIGHT", "summary": "persist", "dod": [], "steps": [] } },
            "panes": [ { "id": "p-xo", "label": "xo", "role": "controller", "ready": true, "connected": true } ]
        })
        .to_string();
        let _ = socket.send(Message::Text(roster)).await;
        tokio::select! {
            _ = tokio::time::sleep(Duration::from_secs(30)) => {}
            _ = async { while let Some(Ok(_)) = socket.recv().await {} } => {}
        }
    })
}

async fn ship_pair(State(cfg): State<ShipCfg>, _b: Json<Value>) -> Json<Value> {
    cfg.pairs.fetch_add(1, Ordering::SeqCst);
    Json(json!({
        "ok": true, "client_id": "c", "scope": "control", "first_bind": true,
        "identity": { "instance_id": IID, "login": "sample-user", "hostname": "test-host", "callsign": "RIPLEY" },
        "expires_at": 1893456000000i64
    }))
}

async fn ship_identity(State(_cfg): State<ShipCfg>) -> Json<Value> {
    Json(
        json!({ "schema": "nostromo.identity/1", "instance_id": IID, "login": "sample-user", "hostname": "test-host", "callsign": "RIPLEY" }),
    )
}

struct Ship {
    endpoint: String,
    pairs: Arc<AtomicUsize>,
}

async fn spawn_ship() -> Ship {
    let pairs = Arc::new(AtomicUsize::new(0));
    let cfg = ShipCfg {
        pairs: pairs.clone(),
    };
    let appr = Router::new()
        .route("/pair", post(ship_pair))
        .route("/api/identity", get(ship_identity))
        .route("/ws", get(ship_ws))
        .with_state(cfg);
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let endpoint = listener.local_addr().unwrap().to_string();
    tokio::spawn(async move {
        let _ = axum::serve(listener, appr.into_make_service()).await;
    });
    Ship { endpoint, pairs }
}

fn ships_of(mgr: &FleetManager) -> Vec<Value> {
    mgr.fleet_snapshot()["ships"]
        .as_array()
        .cloned()
        .unwrap_or_default()
}

async fn wait_docked(mgr: &Arc<FleetManager>, iid: &str, with_roster: bool) {
    for _ in 0..200 {
        if let Some(s) = ships_of(mgr).iter().find(|s| s["instance_id"] == iid) {
            if !with_roster || s["crew"].as_u64().unwrap_or(0) >= 1 {
                return;
            }
        }
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
    panic!(
        "{iid} never docked (roster={with_roster}): {:?}",
        ships_of(mgr)
    );
}

fn file_peers(mgr: &FleetManager) -> Vec<Value> {
    let bytes = std::fs::read(mgr.peers_path()).expect("peers.json exists");
    let v: Value = serde_json::from_slice(&bytes).expect("peers.json is JSON");
    assert_eq!(v["schema"], 1);
    v["peers"].as_array().cloned().unwrap_or_default()
}

#[tokio::test]
async fn a_dock_survives_a_restart_and_an_undock_does_not_come_back() {
    let dir = tempfile::tempdir().unwrap();
    let ship = spawn_ship().await;

    // ---- boot 1: dock the ship ----
    let mgr1 = Arc::new(
        FleetManager::new(dir.path().into(), "c".into())
            .with_poll_interval(Duration::from_millis(200)),
    );
    assert_eq!(mgr1.restore_peers(), 0, "a fresh dir restores nothing");
    let id = mgr1
        .dock(DockRequest {
            endpoint: ship.endpoint.clone(),
            cred_hex: "deadbeefcafe".into(),
            pin: None,
            nickname: Some("RIPLEY-NICK".into()),
            client_label: Some("console-w4".into()),
            client_id: None,
        })
        .await
        .unwrap();
    assert_eq!(id, IID);
    wait_docked(&mgr1, IID, true).await;

    // 1. the record is on disk, 0600, replayable
    let peers = file_peers(&mgr1);
    assert_eq!(peers.len(), 1, "one dock record");
    assert_eq!(peers[0]["instance_id"], IID);
    assert_eq!(peers[0]["endpoint"], ship.endpoint);
    assert_eq!(peers[0]["cred_hex"], "deadbeefcafe");
    assert_eq!(peers[0]["nickname"], "RIPLEY-NICK");
    assert_eq!(peers[0]["client_label"], "console-w4");
    assert!(
        peers[0]["docked_at"].as_str().unwrap_or("").contains('T'),
        "docked_at is rfc3339"
    );
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let mode = std::fs::metadata(mgr1.peers_path())
            .unwrap()
            .permissions()
            .mode()
            & 0o777;
        assert_eq!(mode, 0o600, "peers.json holds the credential — owner-only");
    }
    let pairs_before = ship.pairs.load(Ordering::SeqCst);
    assert_eq!(pairs_before, 1);

    // ---- "systemctl restart": drop the manager, build a NEW one on the same dir ----
    drop(mgr1);
    let mgr2 = Arc::new(
        FleetManager::new(dir.path().into(), "c".into())
            .with_poll_interval(Duration::from_millis(200)),
    );
    assert!(
        ships_of(&mgr2).is_empty(),
        "before restore the new manager knows no ship"
    );
    assert_eq!(mgr2.restore_peers(), 1, "one record restored");
    assert_eq!(
        mgr2.persisted_peer_ids(),
        vec![IID.to_string()],
        "the durable map is populated at load, before the ship answers"
    );
    // 2. the ship is docked again — re-paired with the SAME credential, no browser involved
    wait_docked(&mgr2, IID, true).await;
    let s = ships_of(&mgr2)
        .into_iter()
        .find(|s| s["instance_id"] == IID)
        .unwrap();
    assert_eq!(
        s["nickname"], "RIPLEY-NICK",
        "the nickname survived the restart"
    );
    assert_eq!(s["callsign"], "RIPLEY");
    assert!(
        ship.pairs.load(Ordering::SeqCst) > pairs_before,
        "restore re-presented the credential to the ship (idempotent re-pair)"
    );
    assert_eq!(
        file_peers(&mgr2).len(),
        1,
        "restore re-persists the same single record (no duplicates)"
    );

    // 3. an undock removes the record — it must NOT come back on the next boot
    mgr2.undock(IID, "operator").unwrap();
    assert!(
        file_peers(&mgr2).is_empty(),
        "undock rewrote peers.json without the ship"
    );
    drop(mgr2);
    let mgr3 = Arc::new(FleetManager::new(dir.path().into(), "c".into()));
    assert_eq!(
        mgr3.restore_peers(),
        0,
        "nothing to restore after an undock"
    );
    tokio::time::sleep(Duration::from_millis(300)).await;
    assert!(
        ships_of(&mgr3).is_empty(),
        "the undocked ship stays gone across a restart"
    );
}

// ---- GHOST-RECORD FIX (operator 2026-09-06) ----------------------------------------------
// A dock that pairs but never identifies must NOT register a phantom (instance_id "" /
// callsign null / health unpaired that never clears). A transient identity 401 (the ship's
// bridge learning a fresh cred on its next ≤1 s peer-cache refresh) must still dock.

#[derive(Clone)]
struct FlakyCfg {
    /// how many identity calls to refuse (401) before answering; usize::MAX = always refuse
    refuse: Arc<AtomicUsize>,
    calls: Arc<AtomicUsize>,
}

async fn flaky_identity(State(cfg): State<FlakyCfg>) -> Response {
    let n = cfg.calls.fetch_add(1, Ordering::SeqCst);
    if n < cfg.refuse.load(Ordering::SeqCst) {
        return (
            axum::http::StatusCode::UNAUTHORIZED,
            "NOSTROMO: unpaired or revoked",
        )
            .into_response();
    }
    Json(json!({ "schema": "nostromo.identity/1", "instance_id": IID, "login": "sample-user", "hostname": "test-host", "callsign": "RIPLEY" })).into_response()
}

async fn spawn_flaky_ship(refuse: usize) -> (String, Arc<AtomicUsize>) {
    let calls = Arc::new(AtomicUsize::new(0));
    let cfg = FlakyCfg {
        refuse: Arc::new(AtomicUsize::new(refuse)),
        calls: calls.clone(),
    };
    let pairs = Arc::new(AtomicUsize::new(0));
    let pair_cfg = ShipCfg { pairs };
    let appr = Router::new()
        .route("/pair", post(ship_pair).with_state(pair_cfg))
        .route("/api/identity", get(flaky_identity).with_state(cfg))
        .route(
            "/ws",
            get(ship_ws).with_state(ShipCfg {
                pairs: Arc::new(AtomicUsize::new(0)),
            }),
        );
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let endpoint = listener.local_addr().unwrap().to_string();
    tokio::spawn(async move {
        let _ = axum::serve(listener, appr.into_make_service()).await;
    });
    (endpoint, calls)
}

#[tokio::test]
async fn a_dock_that_pairs_but_never_identifies_is_refused_and_leaves_no_ghost() {
    let dir = tempfile::tempdir().unwrap();
    let (endpoint, calls) = spawn_flaky_ship(usize::MAX).await;
    let mgr = Arc::new(FleetManager::new(dir.path().into(), "c".into()));
    let err = mgr
        .dock(DockRequest {
            endpoint: endpoint.clone(),
            cred_hex: "00".into(),
            pin: None,
            nickname: None,
            client_label: None,
            client_id: None,
        })
        .await
        .expect_err("a ship that never identifies must not dock");
    assert!(err.contains("did not identify"), "honest error: {err}");
    assert!(
        calls.load(Ordering::SeqCst) >= 2,
        "identity was retried, not given up on at once"
    );
    assert!(
        ships_of(&mgr).is_empty(),
        "NO ghost record on the wall: {:?}",
        ships_of(&mgr)
    );
    assert!(
        !mgr.peers_path().exists() || file_peers(&mgr).is_empty(),
        "nothing persisted for a dock that never bound"
    );
    assert!(mgr.persisted_peer_ids().is_empty());
}

#[tokio::test]
async fn a_transient_identity_401_right_after_pair_still_docks() {
    let dir = tempfile::tempdir().unwrap();
    // the ship's peer cache "learns" the cred after two refusals (the ≤1 s refresh window)
    let (endpoint, calls) = spawn_flaky_ship(2).await;
    let mgr = Arc::new(FleetManager::new(dir.path().into(), "c".into()));
    let id = mgr
        .dock(DockRequest {
            endpoint: endpoint.clone(),
            cred_hex: "00".into(),
            pin: None,
            nickname: Some("RIPLEY".into()),
            client_label: None,
            client_id: None,
        })
        .await
        .expect("a transient 401 must not fail the dock");
    assert_eq!(id, IID);
    assert!(calls.load(Ordering::SeqCst) >= 3);
    let s = ships_of(&mgr);
    assert_eq!(
        s.len(),
        1,
        "exactly one record, keyed by the real instance_id — no endpoint-keyed twin"
    );
    assert_eq!(s[0]["instance_id"], IID);
    assert_eq!(file_peers(&mgr).len(), 1);
}

#[tokio::test]
async fn an_unreachable_ship_keeps_its_record_until_explicitly_undocked() {
    let dir = tempfile::tempdir().unwrap();
    // a record for a ship that is NOT listening (a closed port on loopback)
    let dead = {
        let l = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let a = l.local_addr().unwrap().to_string();
        drop(l);
        a
    };
    let store = flagbridge::peers::PeerStore::new(dir.path());
    let mut map = std::collections::BTreeMap::new();
    map.insert(
        "iid-DEAD".to_string(),
        flagbridge::peers::PersistedPeer {
            instance_id: "iid-DEAD".into(),
            endpoint: dead.clone(),
            cred_hex: "00".into(),
            pin: vec![],
            nickname: Some("GHOST".into()),
            client_label: None,
            docked_at: None,
            // A record written before the client_id field existed: the console falls back
            // to its own current id, which is the documented legacy behaviour.
            client_id: None,
        },
    );
    store.save(&map).unwrap();

    let mgr = Arc::new(
        FleetManager::new(dir.path().into(), "c".into())
            .with_poll_interval(Duration::from_millis(200)),
    );
    assert_eq!(mgr.restore_peers(), 1);
    // it never connects, but the record is kept (the restore task keeps retrying)
    tokio::time::sleep(Duration::from_millis(700)).await;
    assert!(
        ships_of(&mgr).is_empty(),
        "an unreachable ship is not a live registration"
    );
    assert_eq!(
        mgr.persisted_peer_ids(),
        vec!["iid-DEAD".to_string()],
        "…but its dock record survives for retry"
    );
    assert_eq!(file_peers(&mgr).len(), 1);
    // 4. an explicit undock of the unreachable ship forgets it (else it returns every boot)
    let label = mgr.undock("iid-DEAD", "operator").unwrap();
    assert_eq!(label.as_deref(), Some("GHOST"));
    assert!(mgr.persisted_peer_ids().is_empty());
    assert!(file_peers(&mgr).is_empty());
    // and an unknown id is still Unknown (the p1_server 404 contract is unchanged)
    assert!(mgr.undock("iid-NOPE", "operator").is_err());
}
