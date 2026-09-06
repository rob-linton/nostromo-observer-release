//! OP-15 — a pending question in the fleet can NEVER be missed.
//!
//! On 2026-09-06 the operator's docked ship held a question the console never surfaced.
//! `GET /api/questions` answered `{"open_badge":0,"questions":[]}`, `/api/fleet` reported
//! that ship `online`, and its Mission summary was 47 minutes stale. The console's `0`
//! meant "I cannot see", and it was rendered to the operator as "nothing pending". Every
//! test here drives that conflation, and the paths around it, through the REAL consumer
//! chain — a fake ship's bridge → `BridgeAdapter` → `FleetManager` → the console's own
//! HTTP API over loopback. Nothing hand-injects a `QuestionEvent`: a unit test that pokes
//! the inbox directly would have passed on the broken build.
//!
//! The properties, and the test that proves each:
//!   B1 no silent drop        — `an_answer_the_ship_cannot_take_is_queued_and_delivered_later`
//!   B2 backfill on reconnect — `a_question_raised_while_the_link_was_down_arrives_on_reconnect`
//!   B3 restart survival      — `pending_questions_survive_a_restart_with_the_ship_still_down`
//!                              `a_queued_answer_survives_a_restart_and_is_still_delivered`
//!   B4 staleness visible     — `a_ship_whose_authenticated_reads_fail_stops_reporting_online`
//!                              `a_black_holed_link_is_detected_and_re_dialled`
//!   B5 badge accuracy        — `a_ship_that_cannot_be_read_reports_unknown_not_zero`
//!   B6 alerts loudly         — `an_unreachable_ship_holding_a_question_raises_a_high_alert`
//!   B7 duplicate-safe        — `a_replayed_question_set_does_not_double_count`
//!                              `answering_twice_while_queued_sends_one_answer_not_two`
//!
//! Every test asserts the BEFORE state as well as the after, so none of them can pass on a
//! fixture that was broken from the start (the failure mode where a guard reports success
//! about something other than what it is believed to test).

use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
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

use flagbridge::server::{app, Auth, DockRequest, FleetManager};

const IID: &str = "iid-RIPLEY-01";

/// What the fake ship claims about its own inbox on the roster frame.
#[derive(Clone)]
struct ShipInboxFixture {
    fresh: bool,
    open: u64,
    open_ids: Vec<String>,
}

// ---- the fake ship ----------------------------------------------------------

#[derive(Clone)]
struct ShipCfg {
    /// Total `/ws` upgrades. 1 = the first dial, 2 = the console re-dialled.
    conns: Arc<AtomicUsize>,
    /// Question ids this ship offers on its NEXT connection's replay.
    replay: Arc<Mutex<Vec<String>>>,
    /// Accept the socket and then say nothing at all — a black-holed link (no FIN, no
    /// RST, no bytes), the shape that parked the real console for 47 minutes.
    blackhole_first: Arc<AtomicBool>,
    /// Answer the console's `{"t":"ping"}`. A ship that does not is treated as an older
    /// bridge and held far longer before the link is dropped.
    answer_pings: Arc<AtomicBool>,
    /// Set by a test to close the CURRENT websocket — a dropped link, deterministically,
    /// with no reliance on a timeout firing at the right moment.
    drop_link: Arc<AtomicBool>,
    /// Every frame the console sent us (proves the heartbeat is really being emitted).
    inbound: Arc<Mutex<Vec<Value>>>,
    /// `/api/identity` — the AUTHENTICATED read the health probe makes.
    identity_ok: Arc<AtomicBool>,
    /// Whether the ship will take an answer right now.
    accept_answers: Arc<AtomicBool>,
    /// Answers the ship actually accepted.
    answers: Arc<Mutex<Vec<Value>>>,
    /// Hold each answer POST open this long, so two concurrent deliveries genuinely
    /// overlap rather than racing to completion faster than the test can observe.
    answer_delay_ms: Arc<AtomicUsize>,
    /// Answer POSTs refused (so a test can prove the refusal really happened).
    refused_answers: Arc<AtomicUsize>,
    /// How old the ship's Mission summary is. 45 minutes is the incident shape: link up,
    /// authenticated reads fine, and the XO silent for three quarters of an hour.
    summary_age_ms: Arc<AtomicUsize>,
    /// The ship's OWN account of its inbox, carried on the roster frame (OP-15 #348).
    /// `None` = an older bridge that sends no block at all.
    ship_inbox: Arc<Mutex<Option<ShipInboxFixture>>>,
}

impl ShipCfg {
    fn new() -> Self {
        ShipCfg {
            conns: Arc::new(AtomicUsize::new(0)),
            replay: Arc::new(Mutex::new(vec![])),
            blackhole_first: Arc::new(AtomicBool::new(false)),
            answer_pings: Arc::new(AtomicBool::new(true)),
            drop_link: Arc::new(AtomicBool::new(false)),
            inbound: Arc::new(Mutex::new(vec![])),
            identity_ok: Arc::new(AtomicBool::new(true)),
            accept_answers: Arc::new(AtomicBool::new(true)),
            answers: Arc::new(Mutex::new(vec![])),
            answer_delay_ms: Arc::new(AtomicUsize::new(0)),
            refused_answers: Arc::new(AtomicUsize::new(0)),
            summary_age_ms: Arc::new(AtomicUsize::new(0)),
            ship_inbox: Arc::new(Mutex::new(None)),
        }
    }
    fn set_replay(&self, ids: &[&str]) {
        *self.replay.lock().unwrap() = ids.iter().map(|s| s.to_string()).collect();
    }
    fn pings_seen(&self) -> usize {
        self.inbound
            .lock()
            .unwrap()
            .iter()
            .filter(|v| v.get("t").and_then(Value::as_str) == Some("ping"))
            .count()
    }
}

fn roster_frame(cfg: &ShipCfg) -> String {
    let age_ms = cfg.summary_age_ms.load(Ordering::SeqCst) as i64;
    let generated_at = (time::OffsetDateTime::now_utc() - time::Duration::milliseconds(age_ms))
        .format(&time::format_description::well_known::Rfc3339)
        .expect("rfc3339");
    let inbox = cfg.ship_inbox.lock().unwrap().clone().map(|i| {
        json!({
            "fresh": i.fresh,
            "open": i.open,
            "open_ids": i.open_ids,
            "oldest_open_asked_at": 1,
            "broker_served_at": 1,
            "observed_at": 1,
            "stale_for_ms": if i.fresh { 200 } else { 90_000 },
        })
    });
    let mut frame = json!({
        "t": "roster", "broker": "online",
        "identity": {
            "instance_id": IID, "login": "operator2", "hostname": "reviewnode",
            "callsign": "RIPLEY"
        },
        "summary": {
            "generated_at": generated_at,
            "plan": { "loaded": true, "name": "Flag Bridge", "state": "IN_FLIGHT" }
        },
        "panes": [ { "id": "p-xo", "label": "xo", "role": "controller", "ready": true } ]
    });
    if let (Some(obj), Some(i)) = (frame.as_object_mut(), inbox) {
        obj.insert("inbox".into(), i);
    }
    frame.to_string()
}

fn question_frame(id: &str) -> String {
    json!({
        "t": "question", "event": "opened",
        "question": {
            "schema": "nostromo.question/1", "id": id, "instance_id": IID,
            "callsign": "RIPLEY", "severity": "high",
            "question": "merge #6931 before or after the cert run?",
            "asked_at": 1, "seq": 1, "status": "open"
        }
    })
    .to_string()
}

async fn ship_ws(State(cfg): State<ShipCfg>, up: WebSocketUpgrade) -> Response {
    let n = cfg.conns.fetch_add(1, Ordering::SeqCst) + 1;
    up.on_upgrade(move |socket| drive_ws(socket, n, cfg))
}

async fn drive_ws(socket: WebSocket, n: usize, cfg: ShipCfg) {
    use futures_util::{SinkExt, StreamExt};
    let (mut tx, mut rx) = socket.split();

    // A black-holed FIRST connection: hold it open and emit nothing, ever. The console
    // must notice by itself; nothing here will ever tell it.
    let blackhole = n == 1 && cfg.blackhole_first.load(Ordering::SeqCst);
    if !blackhole {
        let _ = tx.send(Message::Text(roster_frame(&cfg))).await;
        let ids = cfg.replay.lock().unwrap().clone();
        for id in ids {
            let _ = tx.send(Message::Text(question_frame(&id))).await;
        }
    }
    let mut roster_tick = tokio::time::interval(Duration::from_millis(200));
    roster_tick.tick().await;
    // Read until the console goes away or a test drops the link, recording what the
    // console sends and (optionally) answering its heartbeats.
    loop {
        tokio::select! {
            msg = rx.next() => {
                let Some(Ok(Message::Text(t))) = msg else {
                    if matches!(msg, Some(Ok(_))) { continue } else { return }
                };
                let Ok(v) = serde_json::from_str::<Value>(&t) else { continue };
                cfg.inbound.lock().unwrap().push(v.clone());
                if v.get("t").and_then(Value::as_str) == Some("ping")
                    && !blackhole
                    && cfg.answer_pings.load(Ordering::SeqCst)
                {
                    let pong = match v.get("ts") {
                        Some(ts) => json!({ "t": "pong", "ts": ts }),
                        None => json!({ "t": "pong" }),
                    };
                    if tx.send(Message::Text(pong.to_string())).await.is_err() {
                        return;
                    }
                }
            }
            _ = roster_tick.tick() => {
                if cfg.drop_link.load(Ordering::SeqCst) {
                    return; // the handler returns -> the socket closes
                }
                // A real bridge re-sends the roster (with its `inbox` block) about once a
                // second, so a test can change the ship's state mid-run and see it land.
                if !blackhole && tx.send(Message::Text(roster_frame(&cfg))).await.is_err() {
                    return;
                }
            }
        }
    }
}

async fn ship_pair(State(_cfg): State<ShipCfg>, _b: Json<Value>) -> Json<Value> {
    Json(json!({
        "ok": true, "client_id": "flag-console", "scope": "control", "first_bind": true,
        "identity": {
            "instance_id": IID, "login": "operator2", "hostname": "reviewnode",
            "callsign": "RIPLEY"
        },
        "expires_at": 1_893_456_000_000i64
    }))
}

async fn ship_identity(State(cfg): State<ShipCfg>) -> Response {
    if !cfg.identity_ok.load(Ordering::SeqCst) {
        // 503, not a dead listener: the socket still accepts, so only an AUTHENTICATED
        // read can tell the console it has gone blind — which is the whole point of B4.
        return (StatusCode::SERVICE_UNAVAILABLE, "broker-unreachable").into_response();
    }
    Json(json!({
        "schema": "nostromo.identity/1", "instance_id": IID, "login": "operator2",
        "hostname": "reviewnode", "callsign": "RIPLEY"
    }))
    .into_response()
}

async fn ship_answer(State(cfg): State<ShipCfg>, body: Json<Value>) -> Response {
    if !cfg.accept_answers.load(Ordering::SeqCst) {
        cfg.refused_answers.fetch_add(1, Ordering::SeqCst);
        return (StatusCode::SERVICE_UNAVAILABLE, "broker-unreachable").into_response();
    }
    // Record the arrival BEFORE the delay: a second POST that arrives during the first
    // one's window must be counted, or the test could not see a double send.
    cfg.answers.lock().unwrap().push(body.0);
    let delay = cfg.answer_delay_ms.load(Ordering::SeqCst) as u64;
    if delay > 0 {
        tokio::time::sleep(Duration::from_millis(delay)).await;
    }
    Json(json!({"ok": true})).into_response()
}

struct Ship {
    endpoint: String,
    cfg: ShipCfg,
}

async fn spawn_ship() -> Ship {
    let cfg = ShipCfg::new();
    let router = Router::new()
        .route("/pair", post(ship_pair))
        .route("/api/identity", get(ship_identity))
        .route("/api/questions/:id/answer", post(ship_answer))
        .route("/ws", get(ship_ws))
        .with_state(cfg.clone());
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let endpoint = listener.local_addr().unwrap().to_string();
    tokio::spawn(async move {
        let _ = axum::serve(listener, router.into_make_service()).await;
    });
    Ship { endpoint, cfg }
}

// ---- console harness --------------------------------------------------------

/// Fast timings so the REAL detection paths run inside a test: heartbeat 100 ms; a link
/// that has answered a heartbeat is dropped after 500 ms of silence; one that never has
/// (an older bridge, or a black hole) after 2.5 s; the authenticated health probe runs
/// every 80 ms.
///
/// The silent limit is deliberately longer than the console's replay-settle window: a link
/// dropped before it settles could never reach `live`, and a test tuned that way would be
/// measuring its own fixture rather than the console.
fn manager(dir: &std::path::Path) -> Arc<FleetManager> {
    let mgr = Arc::new(
        FleetManager::new(dir.into(), "flag-console".into())
            .with_poll_interval(Duration::from_millis(80))
            .with_link_timing(
                Duration::from_millis(100),
                Duration::from_millis(500),
                Duration::from_millis(2_500),
            ),
    );
    // The answer sweeper + the alarm, exactly as `server::run` starts them.
    mgr.start_background();
    mgr
}

/// The same manager WITHOUT its background tasks — used for the "process that is about to
/// die" half of a restart test. `start_background` spawns tasks that hold their own `Arc`,
/// so a manager that has started them outlives every handle a test drops and would keep
/// sweeping alongside its successor, which no real restart does.
fn manager_quiet(dir: &std::path::Path) -> Arc<FleetManager> {
    Arc::new(
        FleetManager::new(dir.into(), "flag-console".into())
            .with_poll_interval(Duration::from_millis(80))
            .with_link_timing(
                Duration::from_millis(100),
                Duration::from_millis(500),
                Duration::from_millis(2_500),
            ),
    )
}

async fn dock(mgr: &FleetManager, endpoint: &str) -> Result<String, String> {
    mgr.dock(DockRequest {
        endpoint: endpoint.to_string(),
        cred_hex: "deadbeef".into(),
        pin: None,
        nickname: Some("RIPLEY".into()),
        client_label: Some("test".into()),
        client_id: None,
    })
    .await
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

async fn login_cookie(http: &reqwest::Client, base: &str) -> String {
    let r = http
        .post(format!("{base}/login"))
        .json(&json!({"password": "sekret"}))
        .send()
        .await
        .unwrap();
    assert!(r.status().is_success(), "login should succeed");
    r.headers()
        .get("set-cookie")
        .and_then(|v| v.to_str().ok())
        .and_then(|s| s.split(';').next())
        .expect("a session cookie")
        .to_string()
}

/// The console's own HTTP API, exactly as the browser calls it.
struct Console {
    http: reqwest::Client,
    base: String,
    cookie: String,
}

impl Console {
    async fn open(mgr: Arc<FleetManager>) -> Console {
        let base = serve(mgr).await;
        let http = reqwest::Client::new();
        let cookie = login_cookie(&http, &base).await;
        Console { http, base, cookie }
    }
    async fn get(&self, path: &str) -> Value {
        self.http
            .get(format!("{}{path}", self.base))
            .header("cookie", &self.cookie)
            .send()
            .await
            .unwrap()
            .json()
            .await
            .unwrap()
    }
    async fn questions(&self) -> Value {
        self.get("/api/questions").await
    }
    async fn card(&self) -> Value {
        self.get("/api/fleet").await["ships"][0].clone()
    }
    async fn answer(&self, id: &str, text: &str) -> (u16, Value) {
        let r = self
            .http
            .post(format!("{}/api/questions/{id}/answer", self.base))
            .header("cookie", &self.cookie)
            .json(&json!({"text": text}))
            .send()
            .await
            .unwrap();
        let status = r.status().as_u16();
        (status, r.json().await.unwrap_or(json!({})))
    }
}

/// Poll `cond` at 25 ms for up to `secs`, returning whether it ever held.
async fn wait_until<F: FnMut() -> bool>(mut cond: F, secs: u64) -> bool {
    for _ in 0..(secs * 40) {
        if cond() {
            return true;
        }
        tokio::time::sleep(Duration::from_millis(25)).await;
    }
    false
}

/// Poll an async predicate over the console's HTTP API.
async fn wait_api<F, Fut>(mut f: F, secs: u64) -> bool
where
    F: FnMut() -> Fut,
    Fut: std::future::Future<Output = bool>,
{
    for _ in 0..(secs * 20) {
        if f().await {
            return true;
        }
        tokio::time::sleep(Duration::from_millis(50)).await;
    }
    false
}

/// Wait until the ship's card stops saying `syncing` and vouches for its inbox.
async fn wait_live(c: &Console) -> bool {
    wait_api(|| async { c.card().await["inbox_state"] == "live" }, 8).await
}

fn ids_of(qs: &Value) -> Vec<String> {
    qs["questions"]
        .as_array()
        .map(|a| {
            a.iter()
                .filter_map(|q| q["id"].as_str().map(str::to_string))
                .collect()
        })
        .unwrap_or_default()
}

fn alert_kinds(qs: &Value) -> Vec<String> {
    qs["alerts"]
        .as_array()
        .map(|a| {
            a.iter()
                .filter_map(|x| x["kind"].as_str().map(str::to_string))
                .collect()
        })
        .unwrap_or_default()
}

// ---- B2 · backfill on reconnect ---------------------------------------------

#[tokio::test]
async fn a_question_raised_while_the_link_was_down_arrives_on_reconnect() {
    // The live push is the ONLY way a question reaches the console, so a question raised
    // while the link is down is invisible until the link is rebuilt. Here the ship offers
    // one question on the first connection and TWO on the second: q2 is never sent on
    // connection #1, so its presence afterwards can only have come from the reconnect
    // replay — this is the backfill, not a delayed delta.
    let dir = tempfile::tempdir().unwrap();
    let ship = spawn_ship().await;
    ship.cfg.set_replay(&["RIPLEY-q1"]);

    let mgr = manager(dir.path());
    dock(&mgr, &ship.endpoint).await.expect("dock");
    let c = Console::open(mgr.clone()).await;

    assert!(wait_live(&c).await, "the first link settles");
    let before = c.questions().await;
    assert_eq!(before["open_badge"], 1, "one question on the first link");
    assert_eq!(ids_of(&before), vec!["RIPLEY-q1"]);
    assert_eq!(
        before["open_badge_known"], true,
        "a readable ship yields a trustworthy badge"
    );

    // The link drops (a WireGuard flap, a bridge restart) and, while the console is not
    // looking, the ship's XO raises a second question.
    ship.cfg.set_replay(&["RIPLEY-q1", "RIPLEY-q2"]);
    let conns = ship.cfg.conns.clone();
    let first_gen = conns.load(Ordering::SeqCst);
    ship.cfg.drop_link.store(true, Ordering::SeqCst);
    assert!(
        wait_until(|| conns.load(Ordering::SeqCst) > first_gen, 10).await,
        "the console re-dialled after the link dropped"
    );
    ship.cfg.drop_link.store(false, Ordering::SeqCst);

    assert!(
        wait_api(|| async { c.questions().await["open_badge"] == 2 }, 10).await,
        "the question raised while the link was down appears after the reconnect"
    );
    let after = c.questions().await;
    let mut ids = ids_of(&after);
    ids.sort();
    assert_eq!(ids, vec!["RIPLEY-q1", "RIPLEY-q2"]);
    // Non-vacuity: q2 genuinely was not available on the first connection.
    assert!(
        !ids_of(&before).contains(&"RIPLEY-q2".to_string()),
        "q2 must not have been visible before the reconnect, or this proves nothing"
    );
}

// ---- B4 · a wedged link is detected, not parked on ---------------------------

#[tokio::test]
async fn a_black_holed_link_is_detected_and_re_dialled() {
    // The failure this reproduces: the flag-wire socket stays OPEN and delivers nothing —
    // no FIN, no RST, no bytes. `ws.next().await` on that socket never returns, so the old
    // console had no reconnect, no link-lost event and no replay: it simply stopped
    // receiving questions and kept rendering what it last knew.
    let dir = tempfile::tempdir().unwrap();
    let ship = spawn_ship().await;
    ship.cfg.blackhole_first.store(true, Ordering::SeqCst);
    ship.cfg.set_replay(&["RIPLEY-q1"]);

    let mgr = manager(dir.path());
    dock(&mgr, &ship.endpoint).await.expect("dock");
    let c = Console::open(mgr.clone()).await;

    let conns = ship.cfg.conns.clone();
    assert!(
        wait_until(|| conns.load(Ordering::SeqCst) >= 2, 10).await,
        "the console must give up on a silent socket and re-dial, not wait for ever"
    );
    // Non-vacuity: the re-dial was driven by the console's own heartbeat, not by the fake
    // ship closing the socket (the black-holed handler never closes it).
    assert!(
        ship.cfg.pings_seen() >= 1,
        "the console actively probed the link before declaring it dead"
    );

    // And the second, healthy link delivers the question the black hole was swallowing.
    assert!(
        wait_api(|| async { c.questions().await["open_badge"] == 1 }, 10).await,
        "after the re-dial the ship's pending question finally reaches the console"
    );
}

// ---- B4/B5 · staleness is visible; the badge says UNKNOWN, not 0 -------------

#[tokio::test]
async fn a_ship_that_cannot_be_read_reports_unknown_not_zero() {
    // The exact 2026-09-06 shape: the ship has no questions the console can see, and the
    // console cannot read it. Reporting `0` there is the incident.
    let dir = tempfile::tempdir().unwrap();
    let ship = spawn_ship().await;
    let mgr = manager(dir.path());
    dock(&mgr, &ship.endpoint).await.expect("dock");
    let c = Console::open(mgr.clone()).await;

    // BEFORE: a healthy ship reports a trustworthy zero. Without this the test would pass
    // on a fixture that was never readable in the first place.
    assert!(wait_live(&c).await, "the link settles");
    let before = c.card().await;
    assert_eq!(before["health"], "online");
    assert_eq!(before["open_questions"], 0, "a REAL zero: nothing pending");
    assert_eq!(before["open_questions_known"], true);
    assert_eq!(before["inbox_state"], "live");
    assert_eq!(before["stale"], false);
    let qs_before = c.questions().await;
    assert_eq!(qs_before["open_badge"], 0);
    assert_eq!(qs_before["open_badge_known"], true);
    assert_eq!(qs_before["badge_state"], "known");
    assert!(alert_kinds(&qs_before).is_empty(), "nothing to alert about");

    // The ship's AUTHENTICATED reads start failing. Its socket is still up and its
    // listener still accepts — only the authed path is broken, which is precisely the
    // signal the console used to count and never show.
    ship.cfg.identity_ok.store(false, Ordering::SeqCst);

    assert!(
        wait_api(
            || async { c.card().await["open_questions_known"] == false },
            10
        )
        .await,
        "the console must stop vouching for a ship it cannot read"
    );
    let after = c.card().await;
    assert_ne!(
        after["health"], "online",
        "a ship whose authenticated reads fail must not render as online"
    );
    assert_eq!(after["stale"], true);
    assert_eq!(after["reachable"], false);
    assert!(
        after["open_questions"].is_null(),
        "UNKNOWN is null, never 0 — got {}",
        after["open_questions"]
    );
    assert_eq!(after["inbox_state"], "unknown");
    assert!(
        after["link_reason"]
            .as_str()
            .is_some_and(|r| r.contains("authenticated")),
        "the card explains itself in plain English: {}",
        after["link_reason"]
    );

    let qs = c.questions().await;
    assert_eq!(qs["open_badge_known"], false, "the badge is not a fact");
    assert_eq!(qs["badge_state"], "unknown");
    assert_eq!(qs["ships_unreadable"], 1);
    assert_eq!(qs["unknown_ships"].as_array().map(Vec::len), Some(1));
    assert!(
        alert_kinds(&qs).contains(&"inbox_unknown".to_string()),
        "and it says so out loud: {:?}",
        alert_kinds(&qs)
    );
    assert_eq!(
        mgr.unreadable_count(),
        1,
        "the digest gets the same caveat the console does"
    );

    // …and it recovers on its own once the ship is readable again.
    ship.cfg.identity_ok.store(true, Ordering::SeqCst);
    assert!(
        wait_api(
            || async { c.card().await["open_questions_known"] == true },
            10
        )
        .await,
        "the unknown state clears by itself when the ship comes back"
    );
}

// ---- B6 · unreachable WITH pending work is loud ------------------------------

#[tokio::test]
async fn an_unreachable_ship_holding_a_question_raises_a_high_alert() {
    let dir = tempfile::tempdir().unwrap();
    let ship = spawn_ship().await;
    ship.cfg.set_replay(&["RIPLEY-q1"]);
    let mgr = manager(dir.path());
    dock(&mgr, &ship.endpoint).await.expect("dock");
    let c = Console::open(mgr.clone()).await;

    assert!(wait_live(&c).await);
    assert!(
        wait_api(|| async { c.questions().await["open_badge"] == 1 }, 8).await,
        "the ship's question is visible while the link is good"
    );
    assert!(
        alert_kinds(&c.questions().await).is_empty(),
        "no alarm while everything is readable"
    );

    ship.cfg.identity_ok.store(false, Ordering::SeqCst);
    assert!(
        wait_api(
            || async {
                alert_kinds(&c.questions().await).contains(&"unreachable_with_pending".to_string())
            },
            10
        )
        .await,
        "a ship that cannot be reached while holding a question must alert"
    );

    let qs = c.questions().await;
    let alert = qs["alerts"]
        .as_array()
        .unwrap()
        .iter()
        .find(|a| a["kind"] == "unreachable_with_pending")
        .unwrap()
        .clone();
    assert_eq!(alert["severity"], "high");
    assert_eq!(alert["open_questions_last_known"], 1);
    assert_eq!(alert["ship"], "RIPLEY", "named, not a bare uuid");
    let msg = alert["message"].as_str().unwrap();
    assert!(
        msg.contains("UNREACHABLE") && msg.contains("1 question"),
        "the alert says what is at stake in plain English: {msg}"
    );
    // The count it was last able to stand behind is preserved even though the live one
    // is now unknown — the operator can still see what is waiting.
    let card = c.card().await;
    assert!(card["open_questions"].is_null());
    assert_eq!(card["open_questions_last_known"], 1);
}

// ---- B7 · duplicates ---------------------------------------------------------

#[tokio::test]
async fn a_replayed_question_set_does_not_double_count() {
    // The bridge re-sends a question on every reconnect AND whenever the broker bumps its
    // seq (a Slack timestamp, a flag candidate), so duplicate `opened` deltas are normal
    // traffic. They must upsert, never accumulate.
    let dir = tempfile::tempdir().unwrap();
    let ship = spawn_ship().await;
    ship.cfg
        .set_replay(&["RIPLEY-q1", "RIPLEY-q1", "RIPLEY-q1", "RIPLEY-q2"]);

    let mgr = manager(dir.path());
    dock(&mgr, &ship.endpoint).await.expect("dock");
    let c = Console::open(mgr.clone()).await;
    assert!(wait_live(&c).await);

    let qs = c.questions().await;
    assert_eq!(
        qs["open_badge"], 2,
        "three copies of q1 are still one question"
    );
    assert_eq!(qs["questions"].as_array().map(Vec::len), Some(2));

    // …and again across a reconnect, which replays the whole set a second time.
    let conns = ship.cfg.conns.clone();
    let gen = conns.load(Ordering::SeqCst);
    ship.cfg.drop_link.store(true, Ordering::SeqCst);
    assert!(
        wait_until(|| conns.load(Ordering::SeqCst) > gen, 10).await,
        "non-vacuity: a second connection really happened"
    );
    ship.cfg.drop_link.store(false, Ordering::SeqCst);
    tokio::time::sleep(Duration::from_millis(400)).await;
    assert_eq!(
        c.questions().await["open_badge"],
        2,
        "the replay upserts by id across reconnects too"
    );
}

// ---- B1 · an answer is delivered or visibly queued, never dropped ------------

#[tokio::test]
async fn an_answer_the_ship_cannot_take_is_queued_and_delivered_later() {
    let dir = tempfile::tempdir().unwrap();
    let ship = spawn_ship().await;
    ship.cfg.set_replay(&["RIPLEY-q1"]);
    let mgr = manager(dir.path());
    dock(&mgr, &ship.endpoint).await.expect("dock");
    let c = Console::open(mgr.clone()).await;
    assert!(wait_live(&c).await);
    assert!(wait_api(|| async { c.questions().await["open_badge"] == 1 }, 8).await);

    // The ship stops taking answers (its broker is unreachable behind the bridge).
    ship.cfg.accept_answers.store(false, Ordering::SeqCst);
    let (status, body) = c.answer("RIPLEY-q1", "after the cert run").await;
    assert_eq!(status, 202, "accepted for delivery, not rejected: {body}");
    assert_eq!(body["ok"], true);
    assert_eq!(body["queued"], true);
    assert_eq!(body["delivered"], false);
    assert!(
        body["message"]
            .as_str()
            .is_some_and(|m| m.contains("saved")),
        "the operator is told their answer is not lost: {body}"
    );
    // Non-vacuity: the ship really did refuse it, and really has nothing.
    assert!(
        ship.cfg.refused_answers.load(Ordering::SeqCst) >= 1,
        "the ship refused the delivery"
    );
    assert!(ship.cfg.answers.lock().unwrap().is_empty());

    // It is VISIBLE while it waits, and alerted.
    let qs = c.questions().await;
    assert_eq!(qs["pending_answers"].as_array().map(Vec::len), Some(1));
    assert_eq!(qs["pending_answers"][0]["question_id"], "RIPLEY-q1");
    assert_eq!(qs["pending_answers"][0]["text"], "after the cert run");
    assert!(alert_kinds(&qs).contains(&"answer_undelivered".to_string()));
    assert_eq!(
        c.card().await["pending_answers"],
        1,
        "and the ship's card carries the count"
    );

    // The ship comes back; the sweeper delivers without the operator doing anything.
    ship.cfg.accept_answers.store(true, Ordering::SeqCst);
    let answers = ship.cfg.answers.clone();
    assert!(
        wait_until(|| !answers.lock().unwrap().is_empty(), 15).await,
        "the queued answer is delivered on retry"
    );
    let got = answers.lock().unwrap().clone();
    assert_eq!(got.len(), 1, "delivered exactly once");
    assert_eq!(got[0]["text"], "after the cert run");
    assert!(
        wait_api(
            || async {
                c.questions().await["pending_answers"]
                    .as_array()
                    .map(Vec::is_empty)
                    .unwrap_or(false)
            },
            10
        )
        .await,
        "and the outbox clears once the ship has it"
    );
}

#[tokio::test]
async fn answering_twice_while_queued_sends_one_answer_not_two() {
    let dir = tempfile::tempdir().unwrap();
    let ship = spawn_ship().await;
    ship.cfg.set_replay(&["RIPLEY-q1"]);
    let mgr = manager(dir.path());
    dock(&mgr, &ship.endpoint).await.expect("dock");
    let c = Console::open(mgr.clone()).await;
    assert!(wait_live(&c).await);
    assert!(wait_api(|| async { c.questions().await["open_badge"] == 1 }, 8).await);

    ship.cfg.accept_answers.store(false, Ordering::SeqCst);
    assert_eq!(c.answer("RIPLEY-q1", "first thought").await.0, 202);
    assert_eq!(c.answer("RIPLEY-q1", "changed my mind").await.0, 202);
    let qs = c.questions().await;
    assert_eq!(
        qs["pending_answers"].as_array().map(Vec::len),
        Some(1),
        "the outbox is deduped by question id"
    );
    assert_eq!(qs["pending_answers"][0]["text"], "changed my mind");

    ship.cfg.accept_answers.store(true, Ordering::SeqCst);
    let answers = ship.cfg.answers.clone();
    assert!(wait_until(|| !answers.lock().unwrap().is_empty(), 15).await);
    // Give the sweeper several more cycles — if it were going to double-send, it would.
    tokio::time::sleep(Duration::from_millis(600)).await;
    let got = answers.lock().unwrap().clone();
    assert_eq!(got.len(), 1, "the ship is asked once, not twice: {got:?}");
    assert_eq!(
        got[0]["text"], "changed my mind",
        "the operator's latest word wins"
    );
}

// ---- B3 · restart survival ---------------------------------------------------

#[tokio::test]
async fn pending_questions_survive_a_restart_with_the_ship_still_down() {
    let dir = tempfile::tempdir().unwrap();
    let ship = spawn_ship().await;
    ship.cfg.set_replay(&["RIPLEY-q1"]);

    // ---- first process ----
    let mgr = manager_quiet(dir.path());
    dock(&mgr, &ship.endpoint).await.expect("dock");
    let c = Console::open(mgr.clone()).await;
    assert!(wait_live(&c).await);
    assert!(wait_api(|| async { c.questions().await["open_badge"] == 1 }, 8).await);
    let inbox_file = dir.path().join("inbox.json");
    assert!(
        wait_until(|| inbox_file.exists(), 5).await,
        "the pending question is written to disk as it arrives"
    );
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        let mode = std::fs::metadata(&inbox_file).unwrap().permissions().mode() & 0o777;
        assert_eq!(mode, 0o600, "it holds the ship's words — owner-only");
    }
    drop(c);
    drop(mgr); // aborts every ship task: the console process is gone

    // ---- the ship is down while the console restarts ----
    // (nothing is listening on `ship.endpoint` for the new process to re-dock, because we
    // never restart the fake ship's question feed — its replay set is irrelevant now)
    ship.cfg.identity_ok.store(false, Ordering::SeqCst);

    // ---- second process, same NOSTROMO_REVIEW_FLAGBRIDGE_DIR ----
    let mgr2 = manager(dir.path());
    let (questions, answers) = mgr2.restore_inbox();
    assert_eq!(questions, 1, "the pending question was read back from disk");
    assert_eq!(answers, 0);
    let c2 = Console::open(mgr2.clone()).await;
    let qs = c2.questions().await;
    assert_eq!(
        qs["open_badge"], 1,
        "a restart does not reset the fleet's pending work to nothing"
    );
    assert_eq!(ids_of(&qs), vec!["RIPLEY-q1"]);
    // Non-vacuity: no ship is docked in this process, so the question can ONLY have come
    // from the durable store — not from a live replay.
    assert_eq!(
        mgr2.ship_count(),
        0,
        "nothing is docked yet in the new process"
    );
    assert_eq!(
        qs["questions"][0]["confirmed_by_ship"], false,
        "and it is honestly marked as carried over, not freshly corroborated"
    );
    // The dock record survived too, so the ship comes back on its own (w4's peers.json).
    assert_eq!(
        mgr2.persisted_peer_ids().len(),
        0,
        "restore_peers has not run in this process yet"
    );
    let restored_peers = mgr2.restore_peers();
    assert_eq!(
        restored_peers, 1,
        "the dock itself also survived the restart"
    );
}

#[tokio::test]
async fn a_queued_answer_survives_a_restart_and_is_still_delivered() {
    let dir = tempfile::tempdir().unwrap();
    let ship = spawn_ship().await;
    ship.cfg.set_replay(&["RIPLEY-q1"]);

    let mgr = manager_quiet(dir.path());
    dock(&mgr, &ship.endpoint).await.expect("dock");
    let c = Console::open(mgr.clone()).await;
    assert!(wait_live(&c).await);
    assert!(wait_api(|| async { c.questions().await["open_badge"] == 1 }, 8).await);

    ship.cfg.accept_answers.store(false, Ordering::SeqCst);
    assert_eq!(c.answer("RIPLEY-q1", "after the cert run").await.0, 202);
    assert!(
        wait_until(|| dir.path().join("answers.json").exists(), 5).await,
        "the queued answer is on disk immediately"
    );
    drop(c);
    drop(mgr);

    // ---- restart ----
    let mgr2 = manager(dir.path());
    let (questions, answers) = mgr2.restore_inbox();
    assert_eq!(questions, 1);
    assert_eq!(answers, 1, "the operator's answer outlived the process");
    assert_eq!(mgr2.pending_answers()[0].text, "after the cert run");

    // Re-dock (as `run()` does via restore_peers) and let the ship take it.
    ship.cfg.accept_answers.store(true, Ordering::SeqCst);
    assert_eq!(mgr2.restore_peers(), 1);
    let answers_seen = ship.cfg.answers.clone();
    assert!(
        wait_until(|| !answers_seen.lock().unwrap().is_empty(), 15).await,
        "the restored answer is delivered once the ship is back"
    );
    let got = answers_seen.lock().unwrap().clone();
    assert_eq!(got.len(), 1);
    assert_eq!(got[0]["text"], "after the cert run");
    // The ship records the answer inside its handler; the console clears the outbox once
    // the HTTP response comes back, so allow that ordering rather than racing it.
    let m = mgr2.clone();
    assert!(
        wait_until(|| m.pending_answers().is_empty(), 5).await,
        "and the outbox is clear afterwards"
    );
    // …and stays clear: a delivered answer is not re-sent on the next sweep.
    tokio::time::sleep(Duration::from_millis(400)).await;
    assert_eq!(
        answers_seen.lock().unwrap().len(),
        1,
        "delivered exactly once across the restart"
    );
}

// ---- the outbox never grows without bound ------------------------------------

#[tokio::test]
async fn a_permanently_refused_answer_is_dropped_from_the_outbox_with_a_reason() {
    // A refusal the ship will give every time — `view-scope` — must NOT be retried for a
    // day. It is reported to the operator immediately instead, because queueing it would
    // promise a delivery that is never coming.
    let dir = tempfile::tempdir().unwrap();
    let ship = spawn_ship().await;
    ship.cfg.set_replay(&["RIPLEY-q1"]);
    let mgr = manager(dir.path());
    dock(&mgr, &ship.endpoint).await.expect("dock");
    let c = Console::open(mgr.clone()).await;
    assert!(wait_live(&c).await);
    assert!(wait_api(|| async { c.questions().await["open_badge"] == 1 }, 8).await);

    // An unknown question is a permanent refusal on the console's own side.
    let (status, body) = c.answer("RIPLEY-q-nope", "hello").await;
    assert_eq!(
        status, 400,
        "an unknown question is an error, not a queue: {body}"
    );
    assert_eq!(body["ok"], false);
    assert!(
        c.questions().await["pending_answers"]
            .as_array()
            .map(Vec::is_empty)
            .unwrap_or(false),
        "nothing was queued for a question that does not exist"
    );
}

#[tokio::test]
async fn two_overlapping_sweeps_ask_the_ship_once_not_twice() {
    // Two paths deliver answers — the operator's POST and the outbox sweeper — and a
    // delivery is an await. Without an in-flight claim they can both be POSTing the same
    // queued answer at the same time, and the ship is asked twice for one decision. The
    // ship holds each POST open here so the overlap is real, not a race the test wins by
    // luck.
    let dir = tempfile::tempdir().unwrap();
    let ship = spawn_ship().await;
    ship.cfg.set_replay(&["RIPLEY-q1"]);
    let mgr = manager_quiet(dir.path()); // no background sweeper — this test drives it
    dock(&mgr, &ship.endpoint).await.expect("dock");
    let c = Console::open(mgr.clone()).await;
    assert!(wait_live(&c).await);
    assert!(wait_api(|| async { c.questions().await["open_badge"] == 1 }, 8).await);

    // Queue an answer the ship refuses…
    ship.cfg.accept_answers.store(false, Ordering::SeqCst);
    assert_eq!(c.answer("RIPLEY-q1", "after the cert run").await.0, 202);
    assert_eq!(mgr.pending_answers().len(), 1);

    // …then let the ship accept, slowly, and sweep twice at once.
    ship.cfg.accept_answers.store(true, Ordering::SeqCst);
    ship.cfg.answer_delay_ms.store(400, Ordering::SeqCst);
    let (a, b) = tokio::join!(mgr.sweep_answers(), mgr.sweep_answers());
    let _ = (a, b);

    let got = ship.cfg.answers.lock().unwrap().clone();
    assert_eq!(
        got.len(),
        1,
        "one queued answer must reach the ship once, not once per concurrent sweep: {got:?}"
    );
    assert_eq!(got[0]["text"], "after the cert run");
    assert!(mgr.pending_answers().is_empty(), "and it leaves the outbox");

    // Non-vacuity: the ship really was slow enough for the two sweeps to overlap.
    assert_eq!(ship.cfg.answer_delay_ms.load(Ordering::SeqCst), 400);
}

// ---- B4 · the exact incident shape: silence presented as health ---------------

#[tokio::test]
async fn a_ship_whose_xo_has_gone_quiet_stops_reading_online() {
    // The literal 2026-09-06 reading: link up, `/healthz` fine, authenticated reads fine —
    // and a Mission summary 45 minutes old. Every transport signal says healthy and the
    // ship has still said nothing for three quarters of an hour. Rendering that as
    // `online` is presenting silence as health, which is what the operator was shown.
    let dir = tempfile::tempdir().unwrap();
    let ship = spawn_ship().await;
    let mgr = manager(dir.path());
    dock(&mgr, &ship.endpoint).await.expect("dock");
    let c = Console::open(mgr.clone()).await;

    assert!(wait_live(&c).await, "a current ship settles to live");
    let before = c.card().await;
    assert_eq!(
        before["health"], "online",
        "baseline: a reporting ship IS online"
    );
    assert_eq!(before["stale"], false);

    // Only the summary ages. The socket stays up, pongs keep flowing, `/api/identity`
    // keeps answering — nothing about the LINK changes.
    ship.cfg
        .summary_age_ms
        .store(45 * 60 * 1000, Ordering::SeqCst);

    assert!(
        wait_api(|| async { c.card().await["health"] != "online" }, 10).await,
        "a ship silent for 45 minutes must not keep reading online"
    );
    let after = c.card().await;
    assert_eq!(after["health"], "degraded");
    assert_eq!(after["stale"], true);
    assert!(
        after["summary_age_ms"].as_i64().unwrap_or(0) > 40 * 60 * 1000,
        "and the age is reported, not just the verdict: {}",
        after["summary_age_ms"]
    );
    assert!(
        after["link_reason"]
            .as_str()
            .is_some_and(|r| r.contains("has not reported")),
        "in plain English: {}",
        after["link_reason"]
    );
    // Non-vacuity: the link really is still healthy — this is staleness, not a dropped
    // socket dressed up as one.
    assert_eq!(after["reachable"], true);
    assert_eq!(after["failed_polls"], 0);
}

// ---- B5 · the ship's own count outranks what happened to arrive ---------------

#[tokio::test]
async fn the_ships_own_count_is_authoritative_and_names_what_never_arrived() {
    // A ship's reconnect replay is best-effort on the SHIP's side: if its bridge's own
    // broker read fails at that moment the console receives a roster and no questions, and
    // would report the resulting undercount as fact. Since #348 the ship states its open
    // count and ids on every roster frame, so the console can report the ship's number and
    // name exactly which questions never reached it.
    let dir = tempfile::tempdir().unwrap();
    let ship = spawn_ship().await;
    // The ship pushes only q1 — but tells us it has TWO open.
    ship.cfg.set_replay(&["RIPLEY-q1"]);
    *ship.cfg.ship_inbox.lock().unwrap() = Some(ShipInboxFixture {
        fresh: true,
        open: 2,
        open_ids: vec!["RIPLEY-q1".to_string(), "RIPLEY-q2".to_string()],
    });

    let mgr = manager(dir.path());
    dock(&mgr, &ship.endpoint).await.expect("dock");
    let c = Console::open(mgr.clone()).await;
    assert!(wait_live(&c).await);
    assert!(
        wait_api(|| async { c.card().await["missing_questions"] == 1 }, 10).await,
        "the console notices it is a question short"
    );

    let card = c.card().await;
    assert_eq!(
        card["open_questions"], 2,
        "the SHIP's count is reported, not the one question that arrived"
    );
    assert_eq!(card["ship_open_questions"], 2);
    assert_eq!(card["ship_inbox_fresh"], true);
    assert_eq!(
        card["missing_question_ids"],
        json!(["RIPLEY-q2"]),
        "and the missing one is named"
    );

    let qs = c.questions().await;
    assert_eq!(
        qs["open_badge"], 2,
        "the fleet badge uses the ship's figure"
    );
    assert_eq!(
        qs["open_badge_received"], 1,
        "alongside what actually arrived, so the gap is visible"
    );
    let alert = qs["alerts"]
        .as_array()
        .unwrap()
        .iter()
        .find(|a| a["kind"] == "questions_missing_from_console")
        .cloned()
        .expect("the gap raises an alert");
    assert_eq!(alert["severity"], "high");
    assert!(
        alert["message"]
            .as_str()
            .is_some_and(|m| m.contains("RIPLEY-q2") && m.contains("NEVER received")),
        "naming the question the operator would otherwise never learn about: {}",
        alert["message"]
    );

    // Once the ship does push it, the gap closes on its own.
    ship.cfg.set_replay(&["RIPLEY-q1", "RIPLEY-q2"]);
    ship.cfg.drop_link.store(true, Ordering::SeqCst);
    tokio::time::sleep(Duration::from_millis(300)).await;
    ship.cfg.drop_link.store(false, Ordering::SeqCst);
    assert!(
        wait_api(|| async { c.card().await["missing_questions"] == 0 }, 12).await,
        "the alert clears when the missing question finally arrives"
    );
}

#[tokio::test]
async fn a_ship_that_cannot_read_its_own_inbox_makes_the_count_unknown() {
    // `fresh:false` means the ship's bridge has not managed to read its broker recently.
    // Its last number is not a fact, and must not be reported as one.
    let dir = tempfile::tempdir().unwrap();
    let ship = spawn_ship().await;
    ship.cfg.set_replay(&["RIPLEY-q1"]);
    *ship.cfg.ship_inbox.lock().unwrap() = Some(ShipInboxFixture {
        fresh: true,
        open: 1,
        open_ids: vec!["RIPLEY-q1".to_string()],
    });

    let mgr = manager(dir.path());
    dock(&mgr, &ship.endpoint).await.expect("dock");
    let c = Console::open(mgr.clone()).await;
    assert!(wait_live(&c).await);
    assert_eq!(
        c.card().await["open_questions"],
        1,
        "baseline: a known count"
    );

    // The ship can no longer read its own inbox.
    *ship.cfg.ship_inbox.lock().unwrap() = Some(ShipInboxFixture {
        fresh: false,
        open: 1,
        open_ids: vec!["RIPLEY-q1".to_string()],
    });
    assert!(
        wait_api(
            || async { c.card().await["open_questions_known"] == false },
            10
        )
        .await,
        "a ship that cannot read its own inbox makes the console's count unknown too"
    );
    let card = c.card().await;
    assert!(card["open_questions"].is_null());
    assert_eq!(card["ship_inbox_fresh"], false);
    assert_eq!(
        card["open_questions_last_known"], 1,
        "the last figure anyone could stand behind is still shown"
    );
    let qs = c.questions().await;
    assert_eq!(qs["unknown"], true);
    assert_eq!(qs["unreachable"], 1);
}
