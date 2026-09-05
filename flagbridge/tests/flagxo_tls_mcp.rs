//! RUNTIME-LIVE proof of the flagxo → console `/mcp` TLS trust path (DoD-6). Under the
//! SHIPPED DEFAULT (TLS on) the flagxo's MCP client must trust the console's self-signed
//! cert via the minted `console-ca.crt` (NODE_EXTRA_CA_CERTS) — else it reaches ZERO fleet
//! tools and the whole S8 tier is inoperable. Every other `/mcp` test passes only via
//! plaintext OR `danger_accept_invalid_certs`; THIS one drives a real MCP client whose only
//! trust anchor is `console-ca.crt` (NO danger flag), completing the TLS handshake to
//! `https://127.0.0.1:<port>/mcp` and reading a tool — proving the runtime-live path.

use std::net::SocketAddr;
use std::sync::Arc;

use flagbridge::flagxo::{FlagBridgeTools, FleetSource};
use flagbridge::server::{app, mcp_router, Auth, FleetManager};
use flagbridge::tls::{ensure_ring_provider, load_or_generate_identity};

use rmcp::model::CallToolRequestParams;
use rmcp::transport::streamable_http_client::{
    StreamableHttpClientTransport, StreamableHttpClientTransportConfig,
};
use rmcp::ServiceExt;

const TOKEN: &str = "flag-mcp-tls-test-token-abcdef";

fn tool_json(result: &rmcp::model::CallToolResult) -> serde_json::Value {
    let v = serde_json::to_value(result).unwrap();
    let text = v["content"][0]["text"]
        .as_str()
        .expect("text content block");
    serde_json::from_str(text).expect("tool text is JSON")
}

#[tokio::test]
async fn flagxo_mcp_client_trusts_the_minted_ca_over_tls_and_reads_a_tool() {
    ensure_ring_provider();
    let dir = tempfile::tempdir().unwrap();

    // Mint the console TLS identity (this ALSO writes console-ca.crt — the flagxo trust
    // anchor — into the dir, exactly as run() does before serving TLS).
    let id = load_or_generate_identity(dir.path()).expect("console identity");
    let ca_pem = std::fs::read(dir.path().join("console-ca.crt")).expect("console-ca.crt written");

    // Build the console app + the bearer-guarded /mcp, and serve it over REAL TLS.
    let manager = Arc::new(FleetManager::new(
        dir.path().into(),
        "flag-console-tls".into(),
    ));
    let auth = Arc::new(Auth::new("sekret".into()));
    let source: Arc<dyn FleetSource> = manager.clone();
    let tools = Arc::new(FlagBridgeTools::new(source, dir.path().into()));
    let router = app(manager, auth).merge(mcp_router(tools, TOKEN.to_string()));

    let tls = axum_server::tls_rustls::RustlsConfig::from_pem(
        id.cert_pem.into_bytes(),
        id.key_pem.into_bytes(),
    )
    .await
    .unwrap();
    let handle = axum_server::Handle::new();
    let h = handle.clone();
    let addr: SocketAddr = "127.0.0.1:0".parse().unwrap();
    tokio::spawn(async move {
        let _ = axum_server::bind_rustls(addr, tls)
            .handle(h)
            .serve(router.into_make_service())
            .await;
    });
    let bound = handle
        .listening()
        .await
        .expect("console listening over TLS");

    // A reqwest client whose ONLY added trust anchor is console-ca.crt — NO
    // danger_accept_invalid_certs. This is what NODE_EXTRA_CA_CERTS does for the flagxo's
    // Node client: trust the CA, then validate the served leaf → chain → CA + the SAN.
    // (reqwest013 = the reqwest major rmcp's client uses, so `with_client` accepts it.)
    let client = reqwest013::Client::builder()
        .add_root_certificate(reqwest013::Certificate::from_pem(&ca_pem).expect("ca pem parses"))
        .build()
        .expect("ca-trusting client");

    // Drive a real MCP client over the CA-trusted TLS transport (what the flagxo does).
    let config = StreamableHttpClientTransportConfig::with_uri(format!("https://{bound}/mcp"))
        .auth_header(TOKEN);
    let transport = StreamableHttpClientTransport::with_client(client, config);
    let mcp = ()
        .serve(transport)
        .await
        .expect("MCP initialize over CA-trusted TLS (the runtime-live path)");

    // Read a tool THROUGH the TLS handshake — proves the flagxo reaches the fleet tools.
    let mut plan = CallToolRequestParams::default();
    plan.name = "fleet_plan".into();
    let res = mcp.call_tool(plan).await.expect("fleet_plan over TLS");
    let body = tool_json(&res);
    assert!(
        body.get("loaded").is_some(),
        "a fleet tool was read over the CA-trusted TLS handshake: {body}"
    );

    let _ = mcp.cancel().await;
}
