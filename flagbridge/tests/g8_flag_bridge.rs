//! S8 G-8 verification bar (from the box): the Flag Bridge end-to-end over the REAL
//! `/mcp` transport with a fake ship and a stateful fake Slack. Proves:
//!   (1) verb() refuses `fleet-gate-not-passed` over the wire (G-8 tripwire);
//!   (2) the fleet lease is published on #nostromo-bus and returned by read_bus;
//!   (3) a black-holed ship goes DARK within three polls (LIVE → DARK via failed_polls);
//!   (4) post_flag/post_bus actually deliver (asserted on the Slack sink).
//! The driver→claude→/mcp loop needs a real `claude` (S8.5); its cadence + observe-only
//! gate are proven in the driver unit tests + tests/flag_driver_lease.rs.

use std::collections::HashMap;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use axum::{
    extract::{
        ws::{Message, WebSocket, WebSocketUpgrade},
        Query, State,
    },
    http::StatusCode,
    response::{IntoResponse, Response},
    routing::{get, post},
    Json, Router,
};
use serde_json::{json, Value};

use flagbridge::flagxo::{FlagBridgeSlack, FlagBridgeTools, FleetSource};
use flagbridge::server::{app, mcp_router, Auth, DockRequest, FleetManager};

use rmcp::model::CallToolRequestParams;
use rmcp::transport::streamable_http_client::StreamableHttpClientTransportConfig;
use rmcp::transport::StreamableHttpClientTransport;
use rmcp::ServiceExt;

const IID: &str = "iid-DALLAS-0001";
const TOKEN: &str = "g8-token-abcdef0123";
const BUS: &str = "C06D9A12EB";
const INFORM: &str = "C07A463EA4";

// ---- an abortable fake ship (LIVE via a future-dated summary; killed to black-hole) ----

async fn ship_ws(up: WebSocketUpgrade) -> Response {
    up.on_upgrade(|mut socket: WebSocket| async move {
        // A roster frame carrying a summary with a far-future generated_at → always
        // classified LIVE (age is negative) until the ship is black-holed.
        let roster = json!({
            "t": "roster",
            "panes": [],
            "summary": {
                "schema": "nostromo.harness-summary/1",
                "generated_at": "2099-01-01T00:00:00+00:00",
                "plan": { "loaded": true, "name": "P", "state": "IN_FLIGHT" }
            }
        })
        .to_string();
        let _ = socket.send(Message::Text(roster)).await;
        tokio::time::sleep(Duration::from_secs(30)).await;
    })
}

async fn ship_pair(Json(_b): Json<Value>) -> Json<Value> {
    Json(json!({
        "ok": true, "client_id": "cid-1", "scope": "control", "first_bind": true,
        "identity": { "instance_id": IID, "login": "operator2", "hostname": "reviewnode", "callsign": "DALLAS" },
        "expires_at": 1893456000000i64
    }))
}

/// The health probe target. While `alive`, returns identity (200); once black-holed,
/// returns 503 so the console's health poll fails (get_json accepts only 200) — a fast,
/// deterministic black-hole that survives reqwest keep-alive pooling (aborting the accept
/// loop alone does not, since pooled connections keep being served).
async fn ship_identity(State(alive): State<Arc<AtomicBool>>) -> Response {
    if alive.load(Ordering::SeqCst) {
        Json(json!({
            "schema": "nostromo.identity/1", "instance_id": IID,
            "login": "operator2", "hostname": "reviewnode", "callsign": "DALLAS"
        }))
        .into_response()
    } else {
        StatusCode::SERVICE_UNAVAILABLE.into_response()
    }
}

async fn spawn_fake_ship() -> (String, Arc<AtomicBool>) {
    let alive = Arc::new(AtomicBool::new(true));
    let appr = Router::new()
        .route("/ws", get(ship_ws))
        .route("/pair", post(ship_pair))
        .route("/api/identity", get(ship_identity))
        .with_state(alive.clone());
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    tokio::spawn(async move {
        let _ = axum::serve(listener, appr.into_make_service()).await;
    });
    (addr.to_string(), alive)
}

// ---- a stateful fake Slack ----

#[derive(Clone, Default)]
struct Store(Arc<Mutex<Vec<(String, String, String)>>>);

async fn slack_post(State(s): State<Store>, Json(b): Json<Value>) -> Json<Value> {
    let channel = b["channel"].as_str().unwrap_or("").to_string();
    let text = b["text"].as_str().unwrap_or("").to_string();
    let mut g = s.0.lock().unwrap();
    let ts = format!("17000000{:02}.0", g.len());
    g.push((channel.clone(), ts.clone(), text));
    Json(json!({ "ok": true, "ts": ts, "channel": channel }))
}

async fn slack_history(
    State(s): State<Store>,
    Query(q): Query<HashMap<String, String>>,
) -> Json<Value> {
    let channel = q.get("channel").cloned().unwrap_or_default();
    let g = s.0.lock().unwrap();
    let messages: Vec<Value> = g
        .iter()
        .rev()
        .filter(|(c, _, _)| *c == channel)
        .map(|(_, ts, text)| json!({ "ts": ts, "text": text }))
        .collect();
    Json(json!({ "ok": true, "messages": messages }))
}

async fn spawn_fake_slack() -> (String, Store) {
    let store = Store::default();
    let app = Router::new()
        .route("/chat.postMessage", post(slack_post))
        .route("/conversations.history", get(slack_history))
        .with_state(store.clone());
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let base = format!("http://{}", listener.local_addr().unwrap());
    tokio::spawn(async move {
        let _ = axum::serve(listener, app.into_make_service()).await;
    });
    (base, store)
}

fn tool_json(result: &rmcp::model::CallToolResult) -> Value {
    let v = serde_json::to_value(result).unwrap();
    let text = v["content"][0]["text"].as_str().expect("text content");
    serde_json::from_str(text).expect("tool text is JSON")
}

fn params(name: &str, args: Value) -> CallToolRequestParams {
    let mut p = CallToolRequestParams::default();
    p.name = name.to_string().into();
    if let Value::Object(m) = args {
        if !m.is_empty() {
            p.arguments = Some(m);
        }
    }
    p
}

#[tokio::test]
async fn g8_flag_bridge_end_to_end_over_mcp() {
    let (endpoint, ship_alive) = spawn_fake_ship().await;
    let (slack_base, store) = spawn_fake_slack().await;
    let dir = tempfile::tempdir().unwrap();

    // FleetManager with a short health-poll cadence so DARK-within-3-polls is quick.
    let manager = Arc::new(
        FleetManager::new(dir.path().into(), "flag-console-g8".into())
            .with_poll_interval(Duration::from_millis(150)),
    );
    let iid = manager
        .dock(DockRequest {
            endpoint,
            cred_hex: "cred".into(),
            pin: None,
            nickname: Some("DALLAS".into()),
            client_label: None,
            client_id: None,
        })
        .await
        .expect("dock");
    assert_eq!(iid, IID);

    // Tools wired to the fake Slack sink — shared with the MCP AND used directly for the
    // lease (as the driver would).
    let slack = nostromo_slack::Slack::with_base(Some("xoxb-test".into()), slack_base);
    let source: Arc<dyn FleetSource> = manager.clone();
    let tools = Arc::new(FlagBridgeTools::new(source, dir.path().into()).with_slack(
        FlagBridgeSlack {
            slack,
            inform: INFORM.into(),
            bus: BUS.into(),
        },
    ));

    let auth = Arc::new(Auth::new("sekret".into()));
    let router = app(manager.clone(), auth).merge(mcp_router(tools.clone(), TOKEN.to_string()));
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let base = format!("http://{}", listener.local_addr().unwrap());
    tokio::spawn(async move {
        let _ = axum::serve(listener, router.into_make_service()).await;
    });

    let config =
        StreamableHttpClientTransportConfig::with_uri(format!("{base}/mcp")).auth_header(TOKEN);
    let client =
        ().serve(StreamableHttpClientTransport::from_config(config))
            .await
            .expect("mcp initialize");

    // (1) verb() refuses fleet-gate-not-passed over the wire (G-8 tripwire).
    let r = client
        .call_tool(params(
            "verb",
            json!({ "harness": IID, "kind": "plan.handover" }),
        ))
        .await
        .expect("verb");
    assert_eq!(
        tool_json(&r)["refused"],
        "fleet-gate-not-passed",
        "G-8: verb refused over /mcp"
    );

    // (2) the fleet lease is published on #nostromo-bus and read back via read_bus.
    tools.acquire_lease("flag-g8", 1_000_000).await;
    let r = client
        .call_tool(params("read_bus", json!({})))
        .await
        .expect("read_bus");
    let recs = tool_json(&r)["records"]
        .as_array()
        .cloned()
        .unwrap_or_default();
    assert!(
        recs.iter()
            .any(|x| x["text"].as_str().unwrap_or("").contains("flag_lease")),
        "G-8: read_bus returns the published fleet lease"
    );

    // (4) post_flag + post_bus deliver to Slack (assert on the sink).
    let r = client
        .call_tool(params("post_flag", json!({ "text": "Flag XO on station" })))
        .await
        .expect("post_flag");
    assert_eq!(tool_json(&r)["delivered"], true, "G-8: post_flag delivered");
    let r = client
        .call_tool(params("post_bus", json!({ "text": "nb1|k=hb|m=up" })))
        .await
        .expect("post_bus");
    assert_eq!(tool_json(&r)["delivered"], true, "G-8: post_bus delivered");
    {
        let g = store.0.lock().unwrap();
        assert!(
            g.iter()
                .any(|(c, _, t)| c == INFORM && t.contains("[FLAG]")),
            "G-8: post_flag reached #nostromo-fleet-inform"
        );
        assert!(
            g.iter().any(|(c, _, t)| c == BUS && t.contains("nb1|k=hb")),
            "G-8: post_bus reached #nostromo-bus"
        );
    }

    // (3) LIVE → DARK via failed_polls. First confirm the ship is LIVE (its future-dated
    // summary arrived over the ws), then black-hole it and watch it go DARK within ~3 polls.
    let mut live = false;
    for _ in 0..40 {
        let r = client
            .call_tool(params("list_harnesses", json!({})))
            .await
            .expect("list_harnesses");
        let state = tool_json(&r)["harnesses"]
            .as_array()
            .and_then(|hs| hs.iter().find(|h| h["instance_id"] == IID).cloned())
            .and_then(|h| h["state"].as_str().map(str::to_string));
        if state.as_deref() == Some("live") {
            live = true;
            break;
        }
        tokio::time::sleep(Duration::from_millis(100)).await;
    }
    assert!(live, "the ship is LIVE before being black-holed");

    ship_alive.store(false, Ordering::SeqCst); // black-hole: /api/identity now 503s

    let mut dark = false;
    for _ in 0..40 {
        tokio::time::sleep(Duration::from_millis(150)).await;
        let r = client
            .call_tool(params("list_harnesses", json!({})))
            .await
            .expect("list_harnesses");
        let state = tool_json(&r)["harnesses"]
            .as_array()
            .and_then(|hs| hs.iter().find(|h| h["instance_id"] == IID).cloned())
            .and_then(|h| h["state"].as_str().map(str::to_string));
        if state.as_deref() == Some("dark") {
            dark = true;
            break;
        }
    }
    assert!(dark, "G-8: a black-holed ship goes DARK within three polls");

    let _ = client.cancel().await;
}
