//! The REAL console daemon TLS SERVE path (`server::run()`'s default branch) —
//! previously untested: every other test binds plaintext `axum::serve` on an
//! ephemeral port, so TLS identity generation, the `/mcp` mount UNDER TLS, and
//! graceful shutdown were unproven (`grep server::run flagbridge/tests` = none).
//!
//! This test stands up the daemon over TLS with the SAME code `run()` uses — the
//! real `tls::load_or_generate_identity` (cert generation), the real `app()` +
//! `mcp_router()`, and `axum_server::bind_rustls(...).handle(handle).serve(...)`
//! with `Handle::graceful_shutdown`. The only difference from `run()` is that the
//! test OWNS the `Handle` (to discover the ephemeral port and drive shutdown) and
//! skips the Slack/flagxo/digest side-tasks, which are not the serve path.
//!
//! Scope: the SERVE path only. The flagxo↔console TLS TRUST half (CA / pin
//! distribution to the Flag XO) is deferred pending an operator decision and is
//! NOT exercised here — the client accepts the self-signed cert deliberately
//! (we prove the ship serves TLS, not how trust is distributed).

use std::net::SocketAddr;
use std::path::Path;
use std::sync::Arc;
use std::time::Duration;

use axum_server::tls_rustls::RustlsConfig;
use axum_server::Handle;
use serde_json::json;

use flagbridge::flagxo::{FlagBridgeTools, FleetSource};
use flagbridge::server::{app, mcp_router, Auth, FleetManager};

const TOKEN: &str = "flag-mcp-tls-test-token-abcdef";

/// Bring up the REAL TLS serve exactly as `server::run()`'s default (TLS) branch:
/// generate the console identity, build the RustlsConfig from its PEM, compose the
/// real `app` + `mcp_router`, and serve it under `axum_server::bind_rustls`. Returns
/// the `https://host:port` base, the serve task, and the owned `Handle`.
async fn spawn_tls_console(
    dir: &Path,
) -> (
    String,
    tokio::task::JoinHandle<std::io::Result<()>>,
    Handle<SocketAddr>,
) {
    // Cert generation — the real path (GAP item 1).
    flagbridge::tls::ensure_ring_provider();
    let id = flagbridge::tls::load_or_generate_identity(dir)
        .expect("generate the console's self-signed TLS identity");
    let tls = RustlsConfig::from_pem(id.cert_pem.into_bytes(), id.key_pem.into_bytes())
        .await
        .expect("RustlsConfig from the console identity PEM");

    // The real router: browser app + the bearer-guarded /mcp mounted UNDER TLS (GAP item 2).
    let manager = Arc::new(FleetManager::new(
        dir.into(),
        "flag-console-tls-test".into(),
    ));
    let auth = Arc::new(Auth::new("sekret".into()));
    let source: Arc<dyn FleetSource> = manager.clone();
    let tools = Arc::new(FlagBridgeTools::new(source, dir.into()));
    let router = app(manager, auth).merge(mcp_router(tools, TOKEN.to_string()));

    let handle = Handle::new();
    let h = handle.clone();
    let bind: SocketAddr = "127.0.0.1:0".parse().unwrap();
    let serve = tokio::spawn(async move {
        axum_server::bind_rustls(bind, tls)
            .handle(h)
            .serve(router.into_make_service())
            .await
    });
    let bound = handle
        .listening()
        .await
        .expect("the TLS listener bound and is listening");
    (format!("https://{bound}"), serve, handle)
}

#[tokio::test]
async fn console_serves_tls_with_mcp_and_shuts_down_cleanly() {
    let dir = tempfile::tempdir().unwrap();
    let (base, serve, handle) = spawn_tls_console(dir.path()).await;

    // We prove the SERVE path, not trust distribution — accept the self-signed cert.
    let client = reqwest::Client::builder()
        .danger_accept_invalid_certs(true)
        .build()
        .unwrap();

    // 1. TLS handshake completes against the console identity: /healthz over https.
    let hz = client
        .get(format!("{base}/healthz"))
        .send()
        .await
        .expect("TLS handshake + GET /healthz");
    assert_eq!(hz.status(), 200, "healthz over TLS");
    assert_eq!(hz.text().await.unwrap(), "ok");

    // 2. /mcp is mounted UNDER TLS behind the bearer guard.
    //    (a) no bearer -> 401
    let no_tok = client
        .post(format!("{base}/mcp"))
        .header("content-type", "application/json")
        .header("accept", "application/json, text/event-stream")
        .body("{}")
        .send()
        .await
        .expect("POST /mcp over TLS (no bearer)");
    assert_eq!(no_tok.status(), 401, "no bearer over TLS -> 401");

    //    (b) wrong bearer -> 401
    let bad_tok = client
        .post(format!("{base}/mcp"))
        .header("authorization", "Bearer wrong-token")
        .header("content-type", "application/json")
        .header("accept", "application/json, text/event-stream")
        .body("{}")
        .send()
        .await
        .expect("POST /mcp over TLS (wrong bearer)");
    assert_eq!(bad_tok.status(), 401, "wrong bearer over TLS -> 401");

    //    (c) correct bearer + a real MCP `initialize` -> the service responds over TLS
    //        (the bearer passed AND the rmcp streamable-http service is mounted).
    let init = json!({
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {
            "protocolVersion": "2025-03-26",
            "capabilities": {},
            "clientInfo": { "name": "tls-serve-test", "version": "0" }
        }
    });
    let ok = client
        .post(format!("{base}/mcp"))
        .header("authorization", format!("Bearer {TOKEN}"))
        .header("content-type", "application/json")
        .header("accept", "application/json, text/event-stream")
        .body(init.to_string())
        .send()
        .await
        .expect("POST /mcp over TLS (correct bearer)");
    assert_ne!(ok.status(), 401, "correct bearer passes the guard over TLS");
    assert!(
        ok.status().is_success(),
        "the /mcp service handled initialize over TLS (status {})",
        ok.status()
    );
    // rmcp's streamable-http sets a session id on a successful initialize; the body
    // (SSE or JSON) carries the jsonrpc result. Either proves a real MCP response.
    let had_session = ok.headers().contains_key("mcp-session-id");
    let body = ok.text().await.unwrap_or_default();
    assert!(
        had_session || body.contains("jsonrpc") || body.contains("serverInfo"),
        "a real MCP initialize result came back over TLS (session={had_session}, body={body:?})"
    );

    // 3. Graceful shutdown returns cleanly — the exact mechanism run() uses.
    drop(client); // close pooled keep-alive conns so shutdown need not wait the full grace
    handle.graceful_shutdown(Some(Duration::from_secs(2)));
    let joined = tokio::time::timeout(Duration::from_secs(8), serve)
        .await
        .expect("serve task joined within the grace window")
        .expect("serve task did not panic");
    assert!(
        joined.is_ok(),
        "graceful shutdown returned cleanly: {joined:?}"
    );
}
