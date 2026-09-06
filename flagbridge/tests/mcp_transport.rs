//! S8.4 (live): the flag-bridge `/mcp` transport proven over the REAL wire — a
//! bearer-authed rmcp streamable-HTTP client (exactly what the flagxo `.mcp.json` does)
//! lists the docked harnesses, and `verb()` refuses `fleet-gate-not-passed` THROUGH the
//! transport (G-8 end-to-end, not just against the logic). Also asserts the bearer guard
//! (no/ wrong token → 401 before the MCP service is reached).

use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::Duration;

use axum::{
    extract::{
        ws::{WebSocket, WebSocketUpgrade},
        Path, State,
    },
    response::{IntoResponse, Response},
    routing::{get, post},
    Json, Router,
};
use serde_json::{json, Value};

use flagbridge::flagxo::{FlagBridgeTools, FleetSource};
use flagbridge::server::{app, mcp_router, Auth, DockRequest, FleetManager};

use rmcp::model::CallToolRequestParams;
use rmcp::transport::streamable_http_client::StreamableHttpClientTransportConfig;
use rmcp::transport::StreamableHttpClientTransport;
use rmcp::ServiceExt;

const IID: &str = "iid-DALLAS-0001";
const TOKEN: &str = "flag-mcp-test-token-abcdef";

// ---- a minimal fake ship (pair + identity + an idle ws) ---------------------

struct ShipState {
    pairs: AtomicUsize,
}

async fn ws(State(_st): State<Arc<ShipState>>, up: WebSocketUpgrade) -> Response {
    up.on_upgrade(|socket: WebSocket| async move {
        // Hold the socket open; the daemon's per-ship task just needs a live stream.
        let _ = socket;
        tokio::time::sleep(Duration::from_secs(10)).await;
    })
}

async fn pair(State(st): State<Arc<ShipState>>, Json(_b): Json<Value>) -> Response {
    st.pairs.fetch_add(1, Ordering::SeqCst);
    Json(json!({
        "ok": true, "client_id": "cid-1", "scope": "control", "first_bind": true,
        "identity": { "instance_id": IID, "login": "operator2", "hostname": "reviewnode", "callsign": "DALLAS" },
        "expires_at": 1893456000000i64
    }))
    .into_response()
}

async fn identity() -> Response {
    Json(json!({
        "schema": "nostromo.identity/1", "instance_id": IID,
        "login": "operator2", "hostname": "reviewnode", "callsign": "DALLAS"
    }))
    .into_response()
}

async fn answer(Path(_id): Path<String>, Json(_b): Json<Value>) -> Response {
    Json(json!({ "ok": true })).into_response()
}

async fn spawn_fake_ship() -> String {
    let st = Arc::new(ShipState {
        pairs: AtomicUsize::new(0),
    });
    let appr = Router::new()
        .route("/ws", get(ws))
        .route("/pair", post(pair))
        .route("/api/identity", get(identity))
        .route("/api/questions/:id/answer", post(answer))
        .with_state(st);
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    tokio::spawn(async move {
        let _ = axum::serve(listener, appr.into_make_service()).await;
    });
    addr.to_string() // host:port (dock prepends http://)
}

/// Extract the first text content block from a CallToolResult and parse it as JSON.
fn tool_json(result: &rmcp::model::CallToolResult) -> Value {
    let v = serde_json::to_value(result).unwrap();
    let text = v["content"][0]["text"]
        .as_str()
        .expect("tool returned a text content block");
    serde_json::from_str(text).expect("tool text is JSON")
}

#[tokio::test]
async fn mcp_over_the_wire_lists_harnesses_and_verb_refuses() {
    // 1. Stand up the daemon (browser app + the bearer-guarded /mcp) over plaintext.
    let endpoint = spawn_fake_ship().await;
    let dir = tempfile::tempdir().unwrap();
    let manager = Arc::new(FleetManager::new(
        dir.path().into(),
        "flag-console-test".into(),
    ));
    let iid = manager
        .dock(DockRequest {
            endpoint,
            cred_hex: "control-cred".into(),
            pin: None,
            nickname: Some("DALLAS".into()),
            client_label: None,
            client_id: None,
        })
        .await
        .expect("dock");
    assert_eq!(iid, IID);

    let auth = Arc::new(Auth::new("sekret".into()));
    // Build the ONE shared FlagBridgeTools (as run() does) and hand it to mcp_router.
    let source: Arc<dyn FleetSource> = manager.clone();
    let tools = Arc::new(FlagBridgeTools::new(source, dir.path().into()));
    let router = app(manager, auth).merge(mcp_router(tools, TOKEN.to_string()));
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
    let base = format!("http://{}", listener.local_addr().unwrap());
    tokio::spawn(async move {
        let _ = axum::serve(listener, router.into_make_service()).await;
    });

    // 2. The bearer guard: no token / wrong token → 401 (before the MCP service).
    let http = reqwest::Client::new();
    let no_tok = http
        .post(format!("{base}/mcp"))
        .header("content-type", "application/json")
        .header("accept", "application/json, text/event-stream")
        .body("{}")
        .send()
        .await
        .unwrap();
    assert_eq!(no_tok.status(), 401, "no bearer → 401");
    let bad_tok = http
        .post(format!("{base}/mcp"))
        .header("authorization", "Bearer wrong-token")
        .header("content-type", "application/json")
        .header("accept", "application/json, text/event-stream")
        .body("{}")
        .send()
        .await
        .unwrap();
    assert_eq!(bad_tok.status(), 401, "wrong bearer → 401");

    // 3. A real bearer-authed rmcp client (what the flagxo .mcp.json does).
    let config =
        StreamableHttpClientTransportConfig::with_uri(format!("{base}/mcp")).auth_header(TOKEN);
    let transport = StreamableHttpClientTransport::from_config(config);
    let client = ().serve(transport).await.expect("mcp initialize");

    // list_harnesses returns the docked ship over the wire.
    let mut list = CallToolRequestParams::default();
    list.name = "list_harnesses".into();
    let res = client.call_tool(list).await.expect("list_harnesses");
    let body = tool_json(&res);
    let harnesses = body["harnesses"].as_array().expect("harnesses array");
    assert_eq!(harnesses.len(), 1, "one docked harness");
    assert_eq!(harnesses[0]["instance_id"], IID);
    assert_eq!(harnesses[0]["callsign"], "DALLAS");

    // verb() refuses fleet-gate-not-passed THROUGH the transport (the G-8 tripwire).
    let mut verb = CallToolRequestParams::default();
    verb.name = "verb".into();
    let mut args = serde_json::Map::new();
    args.insert("harness".into(), json!(IID));
    args.insert("kind".into(), json!("plan.handover"));
    args.insert("args".into(), json!({ "plan": "do the thing" }));
    verb.arguments = Some(args);
    let res = client.call_tool(verb).await.expect("verb");
    let body = tool_json(&res);
    assert_eq!(
        body["refused"], "fleet-gate-not-passed",
        "verb is gated over the wire (G-8)"
    );

    // Even a verb call with NO arguments is audited AND refused (the G-8 invariant is
    // literal: no input executes a directive).
    let mut verb_empty = CallToolRequestParams::default();
    verb_empty.name = "verb".into();
    let res = client.call_tool(verb_empty).await.expect("verb no-args");
    assert_eq!(
        tool_json(&res)["refused"],
        "fleet-gate-not-passed",
        "verb refuses even with no args"
    );

    // fleet_plan — the SAFETY-GATE contract over the wire (§9.4.4 / MASTER_PLAN decision-2 /
    // FLEET_PLAN §6 "All verbs OFF by default"). `loaded` MUST gate on the FLEET_STATE
    // oracle, NOT on non-emptiness.
    let fleet_plan = || {
        let mut p = CallToolRequestParams::default();
        p.name = "fleet_plan".into();
        p
    };

    // (a) An EMPTY dir (no FLEET_PLAN.md) is observe-only.
    let res = client
        .call_tool(fleet_plan())
        .await
        .expect("fleet_plan empty");
    assert_eq!(
        tool_json(&res)["loaded"],
        false,
        "no FLEET_PLAN → observe-only"
    );

    // (b) The SHIPPED day-one template is ~3.9 KB of NON-EMPTY prose but MUST parse
    // loaded=false (it declares FLEET_STATE: NONE · loaded=false) — a non-empty check would
    // invert the gate. This is the exact bug the adversary panel found.
    let template = std::fs::read_to_string(concat!(
        env!("CARGO_MANIFEST_DIR"),
        "/flagxo-home/FLEET_PLAN.md"
    ))
    .expect("the shipped template exists");
    std::fs::write(dir.path().join("FLEET_PLAN.md"), &template).unwrap();
    let res = client
        .call_tool(fleet_plan())
        .await
        .expect("fleet_plan template");
    let body = tool_json(&res);
    assert!(
        body["text"].as_str().unwrap().len() > 3000,
        "the non-empty template was actually served (not the empty-dir path)"
    );
    assert_eq!(
        body["loaded"], false,
        "the shipped observe-only template parses loaded=false"
    );

    // (c) An ACTIVE portfolio (FLEET_STATE: IN_FLIGHT) parses loaded=true.
    std::fs::write(
        dir.path().join("FLEET_PLAN.md"),
        "# FLEET_PLAN\n\n**FLEET_STATE: IN_FLIGHT** — the Captain's portfolio is active.\n",
    )
    .unwrap();
    let res = client
        .call_tool(fleet_plan())
        .await
        .expect("fleet_plan active");
    assert_eq!(
        tool_json(&res)["loaded"],
        true,
        "an active (IN_FLIGHT) portfolio parses loaded=true"
    );

    let _ = client.cancel().await;
}
