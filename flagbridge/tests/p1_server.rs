//! P1-server (console UX spec §9.1 V10, §9.2 C3, §9.4 items 3/4/10, §9.6 "P1-server"):
//! (1) ONE documented ship shape, built by `ship_card` and served by BOTH `fleet_snapshot`
//! and `ship_detail` (`label`, `identified`, `summary_age_ms`, the `health`/`xo` enum
//! strings, `dod`/`steps` pass-through); (2) an unknown / undocked ship id is an HTTP 404
//! with the JSON body `{"ok":false,"status":404,"error":"unknown ship"}` on EVERY per-ship
//! route, and every other `/api/*` error — even an axum extractor rejection — is that
//! JSON contract; (3) `DELETE /api/ships/:id` undocks (control scope only, audited,
//! idempotent 404, aborts the ship's stream, drops its inbox questions, removes no
//! on-disk evidence); (4) login-expired routing: API → JSON 401 (+ `reason:"expired"`
//! with a stale cookie), page → `/login?reason=expired&next=…`, `GET /login?next=` and
//! `POST /login` both refuse open redirects server-side.
//!
//! Drives the REAL `app()` router over loopback HTTP (reqwest) against a fake ship
//! (axum) — the same harness shape as `fleet_control.rs` / `daemon.rs`.

use std::sync::atomic::{AtomicUsize, Ordering};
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

use flagbridge::server::{app, Auth, DockRequest, FleetManager};

/// A ship that reports (identity + Mission summary + two crew panes in its roster).
const IID_A: &str = "iid-RIPLEY-01";
/// A ship that never reports a roster (docked, labelled, but silent).
const IID_B: &str = "iid-DALLAS-02";
const COOKIE: &str = "nostromo_flag_session";

/// The ship-shape fields the API doc (ARCHITECTURE.md, "Ship shape") promises. Keep in
/// sync with the doc — this list IS the contract the viewer codes against.
const DOCUMENTED_SHIP_FIELDS: &[&str] = &[
    "instance_id",
    "endpoint",
    "nickname",
    "callsign",
    "label",
    "login_host",
    "health",
    "xo",
    "identified",
    "summary_age_ms",
    "plan",
    "dod",
    "steps",
    "crew",
    "open_questions",
    // OP-15 — the fields that keep "I cannot see" from rendering as "nothing pending".
    "open_questions_known",
    "open_questions_last_known",
    "inbox_state",
    "pending_answers",
    "stale",
    "reachable",
    "link_reason",
    "last_seen_ms",
];
const DOCUMENTED_HEALTH: &[&str] = &["online", "degraded", "link-lost", "unpaired"];
const DOCUMENTED_XO: &[&str] = &[
    "off",
    "busy",
    "idle",
    "stalled",
    "hung",
    "parked",
    "operator",
    "plan-done",
];

type Recorded = Arc<Mutex<Vec<(String, String)>>>;

#[derive(Clone)]
struct ShipCfg {
    iid: &'static str,
    callsign: &'static str,
    scope: &'static str,
    /// Whether the `/ws` stream sends a roster frame (with identity + summary).
    reports: bool,
    /// Whether the stream also opens one Fleet-Inbox question (`<callsign>-q1`).
    asks: bool,
    rec: Recorded,
    /// Live `/ws` sessions the fake ship currently holds (proves an undock closes it).
    ws_live: Arc<AtomicUsize>,
}

/// Decrements the live-WS counter when the handler future ends (client dropped).
struct LiveGuard(Arc<AtomicUsize>);
impl Drop for LiveGuard {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::SeqCst);
    }
}

async fn ship_ws(State(cfg): State<ShipCfg>, up: WebSocketUpgrade) -> Response {
    up.on_upgrade(move |mut socket: WebSocket| async move {
        cfg.ws_live.fetch_add(1, Ordering::SeqCst);
        let _guard = LiveGuard(cfg.ws_live.clone());
        if cfg.reports {
            // A summary stamped a few seconds ago: `summary_age_ms` is a positive number
            // (what this test asserts) AND the ship is genuinely current. A hardcoded past
            // date used to serve both purposes, but since OP-15 a ship whose XO has not
            // reported for over three `/tick` cadences reads `degraded`, not `online` —
            // and this fixture is meant to be the HEALTHY ship.
            let generated_at = time::OffsetDateTime::now_utc()
                - time::Duration::seconds(5);
            let generated_at = generated_at
                .format(&time::format_description::well_known::Rfc3339)
                .expect("rfc3339");
            let roster = json!({
                "t": "roster", "broker": "online",
                "identity": { "instance_id": cfg.iid, "login": "sample-user", "hostname": "test-host", "callsign": cfg.callsign },
                "summary": {
                    "generated_at": generated_at,
                    "plan": {
                        // COMPLETE + a ready controller pane → the `plan-done` XO state.
                        "loaded": true, "name": "NOSTROMO Flag Bridge", "state": "COMPLETE",
                        "summary": "P1-server",
                        "dod": [ { "id": "d1", "text": "shape documented", "done": true } ],
                        "steps": [ { "id": "s1", "text": "land the PR", "state": "COMPLETE" } ]
                    }
                },
                "panes": [
                    { "id": "p-xo", "label": "xo", "role": "controller", "ready": true, "connected": true },
                    { "id": "p-w1", "label": "crew-1", "role": "worker", "ready": false, "connected": true }
                ]
            })
            .to_string();
            let _ = socket.send(Message::Text(roster)).await;
        }
        if cfg.asks {
            let q = json!({
                "t": "question", "event": "opened",
                "question": {
                    "schema": "nostromo.question/1", "id": format!("{}-q1", cfg.callsign),
                    "instance_id": cfg.iid, "callsign": cfg.callsign, "severity": "high",
                    "question": "merge?", "asked_at": 1, "seq": 2, "status": "open"
                }
            })
            .to_string();
            let _ = socket.send(Message::Text(q)).await;
        }
        // Hold the stream open until the CLIENT goes away (an aborted console task drops
        // its socket → `recv` ends → the guard fires), or 30 s.
        tokio::select! {
            _ = tokio::time::sleep(Duration::from_secs(30)) => {}
            _ = async { while let Some(Ok(_)) = socket.recv().await {} } => {}
        }
    })
}

async fn pane_input(
    State(cfg): State<ShipCfg>,
    Path(pane_id): Path<String>,
    Json(body): Json<Value>,
) -> Json<Value> {
    let text = body
        .get("text")
        .and_then(|t| t.as_str())
        .unwrap_or("")
        .to_string();
    cfg.rec.lock().unwrap().push((pane_id, text));
    Json(json!({ "ok": true }))
}

async fn ship_pair(State(cfg): State<ShipCfg>, _b: Json<Value>) -> Json<Value> {
    Json(json!({
        "ok": true, "client_id": "c", "scope": cfg.scope, "first_bind": true,
        "identity": { "instance_id": cfg.iid, "login": "sample-user", "hostname": "test-host", "callsign": cfg.callsign },
        "expires_at": 1893456000000i64
    }))
}

async fn ship_identity(State(cfg): State<ShipCfg>) -> Json<Value> {
    Json(json!({
        "schema": "nostromo.identity/1", "instance_id": cfg.iid, "login": "sample-user",
        "hostname": "test-host", "callsign": cfg.callsign
    }))
}

struct Ship {
    endpoint: String,
    #[allow(dead_code)]
    rec: Recorded,
    ws_live: Arc<AtomicUsize>,
}

/// Spawn a fake ship.
async fn spawn_ship(
    iid: &'static str,
    callsign: &'static str,
    scope: &'static str,
    reports: bool,
    asks: bool,
) -> Ship {
    let rec: Recorded = Arc::new(Mutex::new(Vec::new()));
    let ws_live = Arc::new(AtomicUsize::new(0));
    let cfg = ShipCfg {
        iid,
        callsign,
        scope,
        reports,
        asks,
        rec: rec.clone(),
        ws_live: ws_live.clone(),
    };
    let appr = Router::new()
        .route("/pair", post(ship_pair))
        .route("/api/identity", get(ship_identity))
        .route("/ws", get(ship_ws))
        .route("/api/panes/:id/input", post(pane_input))
        .with_state(cfg);
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let endpoint = listener.local_addr().unwrap().to_string();
    tokio::spawn(async move {
        let _ = axum::serve(listener, appr.into_make_service()).await;
    });
    Ship {
        endpoint,
        rec,
        ws_live,
    }
}

async fn dock(mgr: &FleetManager, endpoint: String, nickname: &str) -> String {
    mgr.dock(DockRequest {
        endpoint,
        cred_hex: "c".into(),
        pin: None,
        nickname: Some(nickname.into()),
        client_label: None,
        client_id: None,
    })
    .await
    .expect("dock")
}

async fn wait_roster(mgr: &Arc<FleetManager>, iid: &str) {
    for _ in 0..100 {
        if mgr
            .ship_detail(iid)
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

async fn wait_open_questions(mgr: &Arc<FleetManager>, n: usize) {
    for _ in 0..100 {
        if mgr.questions_snapshot()["open_badge"] == n {
            return;
        }
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
    panic!("open_badge never reached {n}: {}", mgr.questions_snapshot());
}

async fn wait_ws_live(ship: &Ship, n: usize) {
    for _ in 0..100 {
        if ship.ws_live.load(Ordering::SeqCst) == n {
            return;
        }
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
    panic!(
        "fake ship live /ws sessions never reached {n} (now {})",
        ship.ws_live.load(Ordering::SeqCst)
    );
}

/// Serve the REAL console router over loopback; returns the base URL.
/// Wait until a ship's card reports an authoritative inbox (`inbox_state == "live"`).
/// A fresh link reads `syncing` for a short settle window; asserting a count before that is
/// asserting against a number the console has explicitly declined to vouch for.
async fn wait_inbox_live(mgr: &Arc<FleetManager>, iid: &str) {
    for _ in 0..120 {
        let fleet = mgr.fleet_snapshot();
        if let Some(c) = ships(&fleet).into_iter().find(|s| s["instance_id"] == iid) {
            if c["inbox_state"] == "live" {
                return;
            }
        }
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
    panic!("ship {iid} never reached inbox_state=live");
}

async fn serve(mgr: Arc<FleetManager>) -> String {
    let auth = Arc::new(Auth::new("sekret".into()));
    let router = app(mgr, auth);
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let base = format!("http://{}", listener.local_addr().unwrap());
    tokio::spawn(async move {
        let _ = axum::serve(listener, router.into_make_service()).await;
    });
    base
}

/// Log in and return the `name=value` session cookie.
async fn login_cookie(http: &reqwest::Client, base: &str) -> String {
    let ok = http
        .post(format!("{base}/login"))
        .json(&json!({"password": "sekret"}))
        .send()
        .await
        .unwrap();
    assert!(ok.status().is_success());
    ok.headers()
        .get("set-cookie")
        .and_then(|v| v.to_str().ok())
        .and_then(|s| s.split(';').next())
        .unwrap()
        .to_string()
}

/// Assert the §9.2 C3 error contract on a response: `status`, JSON content-type and the
/// `{"ok":false,"status":N,"error":<msg>}` body. Returns the body for extra checks.
async fn assert_json_err(r: reqwest::Response, status: u16, error: &str, what: &str) -> Value {
    assert_eq!(r.status().as_u16(), status, "{what}: status");
    let body = assert_json_err_any(r, what).await;
    assert_eq!(body["status"], status, "{what}: status field");
    assert_eq!(body["error"], error, "{what}: error");
    body
}

/// The contract's SHAPE only (any status): JSON content-type, `ok:false`, a `status`
/// field equal to the HTTP status, a non-empty `error` string.
async fn assert_json_err_any(r: reqwest::Response, what: &str) -> Value {
    let status = r.status().as_u16();
    assert!(status >= 400, "{what}: an error status, got {status}");
    let ct = r
        .headers()
        .get("content-type")
        .and_then(|v| v.to_str().ok())
        .unwrap_or("")
        .to_string();
    assert!(
        ct.starts_with("application/json"),
        "{what}: a JSON body, never HTML/empty (got content-type {ct:?})"
    );
    let body: Value = r.json().await.expect("a JSON body");
    assert_eq!(body["ok"], false, "{what}: ok");
    assert_eq!(
        body["status"], status,
        "{what}: status field == HTTP status"
    );
    assert!(
        body["error"].as_str().is_some_and(|e| !e.is_empty()),
        "{what}: a non-empty error string: {body}"
    );
    body
}

fn ships(fleet: &Value) -> Vec<Value> {
    fleet["ships"].as_array().cloned().unwrap_or_default()
}
fn find_ship<'a>(ships: &'a [Value], iid: &str) -> Option<&'a Value> {
    ships.iter().find(|s| s["instance_id"] == iid)
}

/// Every documented card field is PRESENT (null allowed where documented, absence not)
/// and the enum strings are in their documented sets.
fn assert_card_shape(s: &Value, what: &str) {
    let obj = s.as_object().expect("a ship is an object");
    for f in DOCUMENTED_SHIP_FIELDS {
        assert!(
            obj.contains_key(*f),
            "{what}: ship {} lacks field {f}",
            s["instance_id"]
        );
    }
    let h = s["health"].as_str().expect("health is a string");
    assert!(
        DOCUMENTED_HEALTH.contains(&h),
        "{what}: health {h:?} is not one of the documented values {DOCUMENTED_HEALTH:?}"
    );
    let xo = s["xo"].as_str().expect("xo is a string");
    assert!(
        DOCUMENTED_XO.contains(&xo),
        "{what}: xo {xo:?} is not one of the documented values {DOCUMENTED_XO:?}"
    );
    // A count, or `null` when the console cannot currently vouch for it (OP-15 B5) —
    // never an array. `null` is only legal alongside `open_questions_known:false`, so the
    // two can never disagree, and `open_questions_last_known` always carries the figure.
    if s["open_questions"].is_null() {
        assert_eq!(
            s["open_questions_known"], false,
            "{what}: a null open_questions must be declared unknown, not silently absent"
        );
        assert_ne!(
            s["inbox_state"], "live",
            "{what}: an unknown count must not claim a live inbox"
        );
    } else {
        assert!(
            s["open_questions"].is_u64(),
            "{what}: open_questions is a count or null"
        );
        assert_eq!(s["open_questions_known"], true, "{what}: a count is known");
    }
    assert!(
        s["open_questions_last_known"].is_u64(),
        "{what}: the last figure the console could stand behind is always present"
    );
    assert!(s["crew"].is_u64(), "{what}: crew is a count");
    assert!(s["identified"].is_boolean(), "{what}: identified is a bool");
}

/// Every `undock` audit row under `<dir>/audit/audit-*.jsonl` (empty when no file yet).
fn undock_rows(dir: &std::path::Path) -> Vec<Value> {
    let audit = dir.join("audit");
    let Ok(entries) = std::fs::read_dir(&audit) else {
        return vec![];
    };
    let mut rows = vec![];
    for e in entries.flatten() {
        let name = e.file_name().to_string_lossy().to_string();
        if !(name.starts_with("audit-") && name.ends_with(".jsonl")) {
            continue;
        }
        for line in std::fs::read_to_string(e.path()).unwrap().lines() {
            let v: Value = serde_json::from_str(line).expect("audit rows are JSON");
            if v["kind"] == "undock" {
                rows.push(v);
            }
        }
    }
    rows
}

// ---- (1) the documented ship shape --------------------------------------------------

#[tokio::test]
async fn ship_shape_has_every_documented_field_on_both_routes() {
    let dir = tempfile::tempdir().unwrap();
    let mgr = Arc::new(FleetManager::new(dir.path().into(), "c".into()));
    let a = spawn_ship(IID_A, "RIPLEY", "control", true, true).await;
    let b = spawn_ship(IID_B, "DALLAS", "control", false, false).await;
    assert_eq!(dock(&mgr, a.endpoint.clone(), "RIPLEY").await, IID_A);
    // Ship B's nickname differs from its callsign so `label` provably prefers the callsign.
    assert_eq!(dock(&mgr, b.endpoint.clone(), "DALLAS-NICK").await, IID_B);
    wait_roster(&mgr, IID_A).await;
    wait_open_questions(&mgr, 1).await;
    // OP-15: a freshly-connected link is `syncing`, not `live` — the ship's replay is still
    // arriving and an empty/partial set there is not evidence of an empty inbox. The card
    // only claims `online` + a trustworthy count once that window has settled.
    wait_inbox_live(&mgr, IID_A).await;
    wait_inbox_live(&mgr, IID_B).await;

    let fleet = mgr.fleet_snapshot();
    let all = ships(&fleet);
    assert_eq!(all.len(), 2, "both ships in the snapshot");
    for s in &all {
        assert_card_shape(s, "fleet_snapshot");
    }
    assert!(
        DOCUMENTED_SHIP_FIELDS.len() >= 15 && DOCUMENTED_XO.len() == 8,
        "non-vacuity: the documented lists were checked"
    );

    // Ship A reported: identified, a numeric non-negative summary age, `plan-done` (a
    // ready controller + plan.state COMPLETE), #322's dod/steps passed through, one
    // open question counted.
    let a_card = find_ship(&all, IID_A).expect("ship A");
    assert_eq!(a_card["label"], "RIPLEY");
    assert_eq!(
        a_card["identified"], true,
        "label + a crew roster/summary → identified"
    );
    let age = a_card["summary_age_ms"]
        .as_i64()
        .expect("summary_age_ms is a number once a summary was reported");
    assert!(age >= 0, "clamped at 0, got {age}");
    assert_eq!(a_card["health"], "online");
    assert_eq!(
        a_card["xo"], "plan-done",
        "the 8th xo value is really produced"
    );
    assert_eq!(a_card["plan"]["name"], "NOSTROMO Flag Bridge");
    assert_eq!(a_card["plan"]["state"], "COMPLETE");
    assert_eq!(a_card["plan"]["loaded"], true);
    assert_eq!(a_card["dod"][0]["id"], "d1", "dod passes through (#322)");
    assert_eq!(a_card["steps"][0]["id"], "s1", "steps pass through (#322)");
    assert_eq!(a_card["crew"], 2, "two panes in the roster");
    assert_eq!(
        a_card["open_questions"], 1,
        "the ship's open question is counted"
    );

    // Ship B is docked + labelled but silent: NOT identified, summary age null, plan
    // null, xo off; label is the CALLSIGN even though a different nickname was given.
    let b_card = find_ship(&all, IID_B).expect("ship B");
    assert_eq!(b_card["label"], "DALLAS", "callsign wins over the nickname");
    assert_eq!(b_card["nickname"], "DALLAS-NICK");
    assert_eq!(
        b_card["identified"], false,
        "a label alone is not identification"
    );
    assert!(
        b_card["summary_age_ms"].is_null(),
        "never reported → null, not 0"
    );
    assert!(b_card["plan"].is_null());
    assert!(b_card["dod"].is_null());
    assert!(b_card["steps"].is_null());
    assert_eq!(b_card["xo"], "off");
    assert_eq!(b_card["crew"], 0);
    assert_eq!(b_card["open_questions"], 0);

    // `ship_detail` is a strict SUPERSET of the card: every card field, same values,
    // plus the drill-in extras.
    for (iid, card) in [(IID_A, a_card), (IID_B, b_card)] {
        let d = mgr.ship_detail(iid).expect("detail");
        assert_card_shape(&d, "ship_detail");
        for f in DOCUMENTED_SHIP_FIELDS {
            if *f == "summary_age_ms" {
                // Time-derived: the two snapshots are taken at different instants, so
                // allow the clock to have moved (same null-ness, ≤ 5 s apart).
                match (d[*f].as_i64(), card[*f].as_i64()) {
                    (Some(x), Some(y)) => assert!(
                        (x - y).abs() <= 5_000,
                        "ship_detail[{f}]={x} vs fleet card[{f}]={y} for {iid}"
                    ),
                    (x, y) => assert_eq!(x, y, "summary_age_ms null-ness for {iid}"),
                }
                continue;
            }
            assert_eq!(
                d[*f], card[*f],
                "ship_detail[{f}] == fleet card[{f}] for {iid}"
            );
        }
        for extra in ["scope", "crew_panes", "summary", "activity", "bus"] {
            assert!(
                d.get(extra).is_some(),
                "drill-in extra {extra} present for {iid}"
            );
        }
    }
    assert_eq!(
        mgr.ship_detail(IID_A).unwrap()["crew_panes"]
            .as_array()
            .map(|p| p.len()),
        Some(2),
        "the drill-in carries the full roster the count summarises"
    );
}

// ---- (2) unknown ship → JSON 404; every /api error is the JSON contract ---------------

#[tokio::test]
async fn unknown_ship_is_a_json_404_on_every_per_ship_route() {
    let dir = tempfile::tempdir().unwrap();
    let mgr = Arc::new(FleetManager::new(dir.path().into(), "c".into()));
    let base = serve(mgr).await;
    let http = reqwest::Client::new();
    let cookie = login_cookie(&http, &base).await;

    let r = http
        .get(format!("{base}/api/ships/nope"))
        .header("cookie", &cookie)
        .send()
        .await
        .unwrap();
    assert_json_err(r, 404, "unknown ship", "GET /api/ships/:id").await;

    let r = http
        .post(format!("{base}/api/ships/nope/input"))
        .header("cookie", &cookie)
        .json(&json!({"pane_id": "p-w1", "text": "hi", "press_enter": true, "confirm": false}))
        .send()
        .await
        .unwrap();
    assert_json_err(r, 404, "unknown ship", "POST /input").await;

    let r = http
        .post(format!("{base}/api/ships/nope/control"))
        .header("cookie", &cookie)
        .json(&json!({"pane_id": "p-w1", "key": "C-c"}))
        .send()
        .await
        .unwrap();
    assert_json_err(r, 404, "unknown ship", "POST /control").await;

    let r = http
        .get(format!("{base}/api/ships/nope/scrollback?pane=p-w1"))
        .header("cookie", &cookie)
        .send()
        .await
        .unwrap();
    assert_json_err(r, 404, "unknown ship", "GET /scrollback").await;

    let r = http
        .delete(format!("{base}/api/ships/nope"))
        .header("cookie", &cookie)
        .send()
        .await
        .unwrap();
    assert_json_err(r, 404, "unknown ship", "DELETE /api/ships/:id").await;

    // The terminal WebSocket route: a genuine upgrade request for an unknown ship is
    // refused with the SAME JSON 404 (it used to be a bare text body).
    let r = http
        .get(format!("{base}/api/ships/nope/ws?pane=p-w1"))
        .header("cookie", &cookie)
        .header("connection", "upgrade")
        .header("upgrade", "websocket")
        .header("sec-websocket-version", "13")
        .header("sec-websocket-key", "dGhlIHNhbXBsZSBub25jZQ==")
        .send()
        .await
        .unwrap();
    assert_json_err(r, 404, "unknown ship", "GET /ws (upgrade)").await;
}

#[tokio::test]
async fn every_api_error_is_the_json_contract_even_extractor_rejections() {
    let dir = tempfile::tempdir().unwrap();
    let mgr = Arc::new(FleetManager::new(dir.path().into(), "c".into()));
    let base = serve(mgr).await;
    let http = reqwest::Client::new();
    let cookie = login_cookie(&http, &base).await;

    // Malformed JSON body → axum's JsonRejection, rewritten into the contract (400/422).
    let r = http
        .post(format!("{base}/api/ships/x/input"))
        .header("cookie", &cookie)
        .header("content-type", "application/json")
        .body("{ not json")
        .send()
        .await
        .unwrap();
    let st = r.status().as_u16();
    assert!(st == 400 || st == 422, "a body rejection, got {st}");
    assert_json_err_any(r, "malformed JSON body").await;

    // Wrong content-type → 415, still JSON.
    let r = http
        .post(format!("{base}/api/ships/x/input"))
        .header("cookie", &cookie)
        .header("content-type", "text/plain")
        .body("pane_id=p")
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 415);
    assert_json_err_any(r, "wrong content-type").await;

    // Wrong method on a real route → 405, JSON.
    let r = http
        .put(format!("{base}/api/fleet"))
        .header("cookie", &cookie)
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 405);
    assert_json_err_any(r, "405 on /api/fleet").await;

    // An unmatched /api path → 404, JSON (never axum's empty fallback body).
    let r = http
        .get(format!("{base}/api/no-such-route"))
        .header("cookie", &cookie)
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 404);
    assert_json_err_any(r, "unmatched /api path").await;

    // Non-ship API errors carry `status` too: an unknown question (400) and a dock of an
    // unreachable endpoint (502).
    let r = http
        .post(format!("{base}/api/questions/NOPE-q9/answer"))
        .header("cookie", &cookie)
        .json(&json!({"text": "yes"}))
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 400);
    assert_json_err_any(r, "unknown question").await;

    let r = http
        .post(format!("{base}/api/dock"))
        .header("cookie", &cookie)
        .json(&json!({"endpoint": "127.0.0.1:1", "cred_hex": "c", "pin": null, "nickname": null, "client_label": null}))
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 502);
    assert_json_err_any(r, "dock of an unreachable endpoint").await;

    // Non-API pages are NOT rewritten (the viewer's plain 404 stays as it was).
    let r = http
        .get(format!("{base}/assets/nope.css"))
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 404);
    assert!(
        !r.headers()
            .get("content-type")
            .and_then(|v| v.to_str().ok())
            .unwrap_or("")
            .starts_with("application/json"),
        "only /api/* is rewritten"
    );
}

// ---- (3) DELETE /api/ships/:id — undock ------------------------------------------------

#[tokio::test]
async fn delete_undocks_a_ship_audits_it_drops_its_questions_and_is_idempotent() {
    let dir = tempfile::tempdir().unwrap();
    let mgr = Arc::new(FleetManager::new(dir.path().into(), "c".into()));
    let ship = spawn_ship(IID_A, "RIPLEY", "control", true, true).await;
    dock(&mgr, ship.endpoint.clone(), "RIPLEY").await;
    wait_roster(&mgr, IID_A).await;
    wait_open_questions(&mgr, 1).await;
    wait_ws_live(&ship, 1).await;
    let base = serve(mgr.clone()).await;
    let http = reqwest::Client::new();
    let cookie = login_cookie(&http, &base).await;
    assert!(
        undock_rows(dir.path()).is_empty(),
        "no undock row before the call"
    );

    // Present before, with its question listed.
    let fleet: Value = http
        .get(format!("{base}/api/fleet"))
        .header("cookie", &cookie)
        .send()
        .await
        .unwrap()
        .json()
        .await
        .unwrap();
    assert!(find_ship(&ships(&fleet), IID_A).is_some());
    let qs: Value = http
        .get(format!("{base}/api/questions"))
        .header("cookie", &cookie)
        .send()
        .await
        .unwrap()
        .json()
        .await
        .unwrap();
    assert_eq!(qs["open_badge"], 1);
    assert_eq!(qs["questions"][0]["id"], "RIPLEY-q1");

    // Undock → {"ok":true}.
    let r = http
        .delete(format!("{base}/api/ships/{IID_A}"))
        .header("cookie", &cookie)
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 200);
    let body: Value = r.json().await.unwrap();
    assert_eq!(body, json!({"ok": true}));

    // Gone from the snapshot, the detail route and the manager …
    let fleet: Value = http
        .get(format!("{base}/api/fleet"))
        .header("cookie", &cookie)
        .send()
        .await
        .unwrap()
        .json()
        .await
        .unwrap();
    assert!(
        find_ship(&ships(&fleet), IID_A).is_none(),
        "an undocked ship disappears from fleet_snapshot"
    );
    assert!(mgr.ship_detail(IID_A).is_none());
    let r = http
        .get(format!("{base}/api/ships/{IID_A}"))
        .header("cookie", &cookie)
        .send()
        .await
        .unwrap();
    assert_json_err(r, 404, "unknown ship", "GET after undock").await;

    // … its stream is really stopped (the fake ship sees its /ws session close) …
    wait_ws_live(&ship, 0).await;

    // … and its inbox questions went with it: no phantom question outlives the ship.
    let qs: Value = http
        .get(format!("{base}/api/questions"))
        .header("cookie", &cookie)
        .send()
        .await
        .unwrap()
        .json()
        .await
        .unwrap();
    assert_eq!(
        qs["open_badge"], 0,
        "the undocked ship's question is dropped: {qs}"
    );
    assert_eq!(qs["questions"].as_array().map(|a| a.len()), Some(0));
    let r = http
        .post(format!("{base}/api/questions/RIPLEY-q1/answer"))
        .header("cookie", &cookie)
        .json(&json!({"text": "yes"}))
        .send()
        .await
        .unwrap();
    assert_eq!(
        r.status(),
        400,
        "answering a dropped question is a contract error"
    );
    assert_json_err_any(r, "answer after undock").await;

    // Audited: kind=undock, who, ship id, label — and only ONE row.
    let rows = undock_rows(dir.path());
    assert_eq!(rows.len(), 1, "exactly one undock audit row: {rows:?}");
    assert_eq!(rows[0]["pane"], IID_A, "ship id");
    assert_eq!(rows[0]["ship_label"], "RIPLEY", "label at undock time");
    assert_eq!(rows[0]["origin_label"], "flag-console", "who");
    assert!(rows[0]["ts"].as_str().is_some());
    assert!(
        rows[0].get("payload_blake3").is_none(),
        "an undock row carries no payload"
    );

    // Idempotent: a second DELETE is the 404 contract, and writes NO second audit row.
    let r = http
        .delete(format!("{base}/api/ships/{IID_A}"))
        .header("cookie", &cookie)
        .send()
        .await
        .unwrap();
    assert_json_err(r, 404, "unknown ship", "second DELETE").await;
    assert_eq!(
        undock_rows(dir.path()).len(),
        1,
        "no audit row for the no-op"
    );

    // On-disk evidence is NOT removed by an undock — the audit log (the only on-disk
    // artefact this ship produced) is still there, still readable.
    assert!(
        dir.path().join("audit").is_dir(),
        "undock drops the registration only, never on-disk evidence"
    );

    // And the ship can dock again afterwards (the registration was the only thing
    // dropped) — a fresh stream, a fresh card.
    assert_eq!(dock(&mgr, ship.endpoint.clone(), "RIPLEY").await, IID_A);
    wait_roster(&mgr, IID_A).await;
    wait_ws_live(&ship, 1).await;
}

#[tokio::test]
async fn a_same_id_redock_replaces_and_stops_the_previous_stream() {
    let dir = tempfile::tempdir().unwrap();
    let mgr = Arc::new(FleetManager::new(dir.path().into(), "c".into()));
    let ship = spawn_ship(IID_A, "RIPLEY", "control", true, false).await;
    dock(&mgr, ship.endpoint.clone(), "RIPLEY").await;
    wait_roster(&mgr, IID_A).await;
    wait_ws_live(&ship, 1).await;

    // Re-dock the same ship: the displaced registration's stream is aborted, so the
    // fake ship never holds two live sessions for one console.
    dock(&mgr, ship.endpoint.clone(), "RIPLEY-2").await;
    wait_roster(&mgr, IID_A).await;
    for _ in 0..40 {
        tokio::time::sleep(Duration::from_millis(50)).await;
        assert!(
            ship.ws_live.load(Ordering::SeqCst) <= 1,
            "a re-dock must not leak the previous stream"
        );
    }
    wait_ws_live(&ship, 1).await;
    assert_eq!(mgr.ship_detail(IID_A).unwrap()["nickname"], "RIPLEY-2");
    assert_eq!(mgr.fleet_snapshot()["ships"].as_array().unwrap().len(), 1);
}

#[tokio::test]
async fn delete_is_refused_for_a_view_scope_console() {
    let dir = tempfile::tempdir().unwrap();
    let mgr = Arc::new(FleetManager::new(dir.path().into(), "c".into()));
    let ship = spawn_ship(IID_A, "RIPLEY", "view", true, false).await;
    dock(&mgr, ship.endpoint.clone(), "RIPLEY").await;
    wait_roster(&mgr, IID_A).await;
    let base = serve(mgr.clone()).await;
    let http = reqwest::Client::new();
    let cookie = login_cookie(&http, &base).await;

    let r = http
        .delete(format!("{base}/api/ships/{IID_A}"))
        .header("cookie", &cookie)
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 403, "view scope may not undock");
    let body: Value = r.json().await.unwrap();
    assert_eq!(body["ok"], false);
    assert_eq!(body["status"], 403);
    assert!(
        body["error"].as_str().unwrap().starts_with("view-scope"),
        "names the refusal: {body}"
    );

    // Still docked, stream still up, and nothing was audited as an undock.
    assert!(mgr.ship_detail(IID_A).is_some(), "the ship stays docked");
    assert_eq!(ship.ws_live.load(Ordering::SeqCst), 1);
    assert!(
        undock_rows(dir.path()).is_empty(),
        "a refused undock is not an undock"
    );

    // And with no session at all, DELETE is the JSON 401 — never reaching the scope gate.
    let r = http
        .delete(format!("{base}/api/ships/{IID_A}"))
        .send()
        .await
        .unwrap();
    assert_json_err(r, 401, "unauthorized", "DELETE without a session").await;
    assert!(mgr.ship_detail(IID_A).is_some());
}

// ---- (4) login-expired routing + `next` at both ends --------------------------------

#[tokio::test]
async fn expired_session_routes_api_to_json_401_and_pages_to_login_with_next() {
    let dir = tempfile::tempdir().unwrap();
    let mgr = Arc::new(FleetManager::new(dir.path().into(), "c".into()));
    let base = serve(mgr).await;
    // No redirect-following: we assert on the Location header itself.
    let http = reqwest::Client::builder()
        .redirect(reqwest::redirect::Policy::none())
        .build()
        .unwrap();
    let location = |r: &reqwest::Response| {
        r.headers()
            .get("location")
            .and_then(|v| v.to_str().ok())
            .unwrap_or("")
            .to_string()
    };

    // API, no cookie → JSON 401 (never a redirect), no `reason`.
    let r = http.get(format!("{base}/api/fleet")).send().await.unwrap();
    let body = assert_json_err(r, 401, "unauthorized", "API without a session").await;
    assert!(body.get("reason").is_none(), "never logged in ≠ expired");

    // API, a stale/garbage cookie → still JSON 401, now with the `expired` tell so a
    // running SPA can route itself to /login?reason=expired.
    let r = http
        .get(format!("{base}/api/fleet"))
        .header("cookie", format!("{COOKIE}=garbage"))
        .send()
        .await
        .unwrap();
    let body = assert_json_err(r, 401, "unauthorized", "API with an expired session").await;
    assert_eq!(body["reason"], "expired");

    // Page, no cookie → /login carrying next=<original path> (NOT `expired`: the
    // operator never logged in).
    let r = http.get(format!("{base}/")).send().await.unwrap();
    assert!(
        r.status().is_redirection(),
        "page → redirect, got {}",
        r.status()
    );
    assert_eq!(location(&r), "/login?next=/");

    // Page with a query → the query survives inside `next`, percent-encoded so it can't
    // be confused with /login's own parameters.
    let r = http
        .get(format!("{base}/?tab=fleet&x=1"))
        .send()
        .await
        .unwrap();
    assert!(r.status().is_redirection());
    assert_eq!(location(&r), "/login?next=/%3Ftab%3Dfleet%26x%3D1");

    // Page with a cookie that no longer verifies → reason=expired + next.
    let r = http
        .get(format!("{base}/"))
        .header("cookie", format!("{COOKIE}=garbage"))
        .send()
        .await
        .unwrap();
    assert!(r.status().is_redirection());
    assert_eq!(location(&r), "/login?reason=expired&next=/");

    // The server's own redirects are always accepted by the /login `next` gate.
    let r = http
        .get(format!(
            "{base}/login?reason=expired&next=/%3Ftab%3Dfleet%26x%3D1"
        ))
        .send()
        .await
        .unwrap();
    assert_eq!(r.status(), 200, "a server-vetted next serves the page");
}

#[tokio::test]
async fn login_page_strips_an_unvetted_next_before_the_client_sees_it() {
    let dir = tempfile::tempdir().unwrap();
    let mgr = Arc::new(FleetManager::new(dir.path().into(), "c".into()));
    let base = serve(mgr).await;
    let http = reqwest::Client::builder()
        .redirect(reqwest::redirect::Policy::none())
        .build()
        .unwrap();
    let location = |r: &reqwest::Response| {
        r.headers()
            .get("location")
            .and_then(|v| v.to_str().ok())
            .unwrap_or("")
            .to_string()
    };

    // The tab/newline bypass of a client-side `^/(?![/\\])` check: the browser's URL
    // parser strips the TAB and navigates to //evil.com. The server never lets that
    // `next` reach the page — it bounces to a clean /login.
    let bad = [
        "/%09/evil.com",
        "/%0A/evil.com",
        "/%0D%0A/evil.com",
        "/%09%5Cevil.com",
        "//evil.com",
        "/%5Cevil.com",
        "https://evil.com/",
        "javascript:alert(1)",
        "evil.com",
    ];
    for n in bad {
        let r = http
            .get(format!("{base}/login?next={n}"))
            .send()
            .await
            .unwrap();
        assert!(
            r.status().is_redirection(),
            "next={n}: bounced, got {}",
            r.status()
        );
        assert_eq!(location(&r), "/login", "next={n}: stripped");
    }
    assert_eq!(bad.len(), 9, "non-vacuity");

    // `reason=expired` survives the strip so the page can still say why.
    let r = http
        .get(format!("{base}/login?reason=expired&next=/%09/evil.com"))
        .send()
        .await
        .unwrap();
    assert!(r.status().is_redirection());
    assert_eq!(location(&r), "/login?reason=expired");

    // A same-origin `next` (and no `next`) serves the page.
    for u in [
        "/login",
        "/login?next=/fleet",
        "/login?next=/%3Ftab%3Dfleet",
        "/login?reason=expired&next=/",
    ] {
        let r = http.get(format!("{base}{u}")).send().await.unwrap();
        assert_eq!(r.status(), 200, "{u} serves the login page");
        let ct = r
            .headers()
            .get("content-type")
            .and_then(|v| v.to_str().ok())
            .unwrap_or("")
            .to_string();
        assert!(ct.starts_with("text/html"), "{u}: html, got {ct}");
    }
}

#[tokio::test]
async fn login_honours_a_same_origin_next_and_rejects_open_redirects() {
    let dir = tempfile::tempdir().unwrap();
    let mgr = Arc::new(FleetManager::new(dir.path().into(), "c".into()));
    let base = serve(mgr).await;
    let http = reqwest::Client::new();

    let login = |next: Option<&str>| {
        let mut body = json!({"password": "sekret"});
        if let Some(n) = next {
            body["next"] = json!(n);
        }
        http.post(format!("{base}/login")).json(&body)
    };

    // A same-origin relative path (with a query) is echoed back for the client to follow.
    let r = login(Some("/fleet?x=1")).send().await.unwrap();
    assert_eq!(r.status(), 200);
    assert!(
        r.headers().get("set-cookie").is_some(),
        "a session was minted"
    );
    let body: Value = r.json().await.unwrap();
    assert_eq!(body["ok"], true);
    assert_eq!(body["next"], "/fleet?x=1");

    // No `next` → `/` (the field is optional; the old client body still works).
    let body: Value = login(None).send().await.unwrap().json().await.unwrap();
    assert_eq!(body, json!({"ok": true, "next": "/"}));

    // Open-redirect shapes collapse to `/` — the login still succeeds (a session is
    // minted), only the destination is refused.
    let rejected = [
        "//evil.com",
        "/\\evil.com",
        "/\t/evil.com",
        "/\n/evil.com",
        "https://evil.com/",
        "javascript:alert(1)",
        "evil.com",
        "/ok\r\nSet-Cookie: x=y",
    ];
    for bad in rejected {
        let r = login(Some(bad)).send().await.unwrap();
        assert_eq!(r.status(), 200, "login itself succeeds for {bad:?}");
        assert!(r.headers().get("set-cookie").is_some());
        let body: Value = r.json().await.unwrap();
        assert_eq!(
            body["next"], "/",
            "open redirect {bad:?} must fall back to /"
        );
    }
    assert_eq!(rejected.len(), 8, "non-vacuity");

    // A wrong password is the JSON 401 contract (no session, no `next`).
    let r = http
        .post(format!("{base}/login"))
        .json(&json!({"password": "nope", "next": "/fleet"}))
        .send()
        .await
        .unwrap();
    assert!(r.headers().get("set-cookie").is_none());
    assert_json_err(r, 401, "unauthorized", "bad password").await;
}
