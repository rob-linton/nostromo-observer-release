//! `nostromo-bridge` — the NOSTROMO Remote Bridge.
//!
//! A standalone, password-gated, WireGuard-facing sidecar that mirrors every
//! orchestrator term pane to a phone / second laptop and proxies keystrokes
//! back — WITHOUT touching the live broker process. It reverse-proxies the
//! read-only broker surface (`GET /panes`, the additive `GET /panes/:id/output`
//! raw-colour stream, and `POST /panes/:id/{input,control}`), injecting the
//! broker's bearer token so the browser never sees it. Browsers authenticate
//! to the bridge with a username + password and ride a signed session cookie.
//!
//! The broker's single per-pane `ws_in_tx` term channel is never opened here,
//! so the bridge cannot hijack a pane or disturb the fleet. See SECURITY notes
//! in `auth.rs`.

mod auth;
mod broker;
mod bus;
mod fanout;

use anyhow::Context;
use arc_swap::ArcSwap;
use axum::{
    extract::{Path, State},
    http::{header, StatusCode},
    middleware,
    response::{IntoResponse, Redirect, Response},
    routing::{get, post},
    Json, Router,
};
use dashmap::DashMap;
use rand::RngCore;
use rust_embed::RustEmbed;
use serde_json::json;
use std::collections::VecDeque;
use std::net::SocketAddr;
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::{SystemTime, UNIX_EPOCH};
use tokio::sync::broadcast;

#[derive(RustEmbed)]
#[folder = "viewer/"]
struct Assets;

/// A connected browser viewer (one per live `/ws` connection).
#[derive(Clone, serde::Serialize)]
pub struct ClientInfo {
    pub id: u64,
    pub ip: String,
    pub since_ms: i64,
}

// Loopback by default (safest on a shared multi-user host). setup.sh writes the
// session's BRIDGE_BIND=127.0.0.1:892N; expose remotely only by setting
// BRIDGE_BIND to a WireGuard IP with BRIDGE_PASS. Never default to 0.0.0.0.
const DEFAULT_BIND: &str = "127.0.0.1:8911";
const DEFAULT_BROKER_HTTP: &str = "http://127.0.0.1:8910";
/// Max bytes the bridge retains per pane for a freshly-connected browser's
/// initial paint (matches the broker observe snapshot cap).
pub const PANE_RING_CAP: usize = 256 * 1024;
/// Browser fan-out channel depth. A browser that lags this far gets a resync.
const FAN_CHANNEL_CAP: usize = 2048;

/// Shared bridge state.
#[derive(Clone)]
pub struct AppState {
    pub inner: Arc<Inner>,
}

pub struct Inner {
    pub broker_http: String,
    pub broker_ws: String,
    pub broker_token: String,
    pub http: reqwest::Client,
    pub creds: auth::Creds,
    pub secret: [u8; 32],
    pub secure_cookie: bool,
    pub started_at_ms: i64,
    /// Latest roster (already shaped for the browser). Source of truth for
    /// `GET /api/panes` and per-pane role lookups (controller auto-allow).
    pub roster: ArcSwap<Vec<fanout::PaneSummary>>,
    /// Latest ship identity + Mission summary (S4.4 / H10), embedded in the
    /// roster envelope. Refreshed by the roster loop and read by the
    /// browser-connect initial send. `Null` until the first successful fetch.
    pub identity: ArcSwap<serde_json::Value>,
    pub summary: ArcSwap<serde_json::Value>,
    /// Per-pane hubs: recent raw-byte ring + the upstream task handle.
    pub hubs: DashMap<String, Arc<fanout::PaneHub>>,
    /// Bridge → browsers fan-out (pre-serialized JSON envelopes).
    pub fan_tx: broadcast::Sender<String>,
    /// Whether the bridge can currently reach the broker (false after repeated
    /// roster-poll failures). Drives the roster's `broker` flag so the UI shows
    /// a real outage instead of a frozen-but-live-looking fleet.
    pub broker_online: std::sync::atomic::AtomicBool,
    /// Connected browser viewers — one entry per live `/ws` connection. Surfaced
    /// to every client as the yellow "VIEWERS" boxes so it's obvious who's on.
    pub clients: DashMap<u64, ClientInfo>,
    pub next_client_id: std::sync::atomic::AtomicU64,
    /// Where the broker writes its bus log (`bus-YYYY-MM-DD.jsonl`).
    pub observer_dir: PathBuf,
    /// Recent bus events (tailed from the broker's bus log) for the NOSTROMO-LINK
    /// rail's TRAFFIC LOG — replayed to a viewer on connect, streamed live after.
    pub bus_ring: Mutex<VecDeque<serde_json::Value>>,
}

impl std::ops::Deref for AppState {
    type Target = Inner;
    fn deref(&self) -> &Self::Target {
        &self.inner
    }
}

pub fn now_millis() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as i64)
        .unwrap_or(0)
}

fn main() -> anyhow::Result<()> {
    if !(std::env::var("NOSTROMO_LIVE_OPT_IN").as_deref() == Ok("1")) {
        eprintln!("Review service is off. NOSTROMO_LIVE_OPT_IN=1 is required in an isolated test account.");
        std::process::exit(2);
    }
    init_tracing();
    tokio::runtime::Builder::new_multi_thread()
        .enable_all()
        .build()?
        .block_on(async_main())
}

async fn async_main() -> anyhow::Result<()> {
    let bind: SocketAddr = std::env::var("BRIDGE_BIND")
        .unwrap_or_else(|_| DEFAULT_BIND.into())
        .parse()
        .context("BRIDGE_BIND must be host:port")?;

    let broker_http =
        std::env::var("BROKER_HTTP").unwrap_or_else(|_| DEFAULT_BROKER_HTTP.into());
    let broker_ws = std::env::var("BROKER_WS")
        .unwrap_or_else(|_| broker_http.replacen("http", "ws", 1));

    let broker_token = load_broker_token().context("reading broker bearer token")?;

    let creds = auth::Creds::from_env();
    if creds.is_default() {
        anyhow::bail!("Supply an isolated BRIDGE_PASS for review");
    }

    let mut secret = [0u8; 32];
    rand::thread_rng().fill_bytes(&mut secret);

    let (fan_tx, _) = broadcast::channel(FAN_CHANNEL_CAP);

    let state = AppState {
        inner: Arc::new(Inner {
            broker_http,
            broker_ws,
            broker_token,
            http: reqwest::Client::new(),
            creds,
            secret,
            secure_cookie: std::env::var("BRIDGE_SECURE_COOKIE").as_deref() == Ok("1"),
            started_at_ms: now_millis(),
            roster: ArcSwap::from_pointee(Vec::new()),
            identity: ArcSwap::from_pointee(serde_json::Value::Null),
            summary: ArcSwap::from_pointee(serde_json::Value::Null),
            hubs: DashMap::new(),
            fan_tx,
            broker_online: std::sync::atomic::AtomicBool::new(true),
            clients: DashMap::new(),
            next_client_id: std::sync::atomic::AtomicU64::new(1),
            observer_dir: observer_term_dir()?,
            bus_ring: Mutex::new(VecDeque::new()),
        }),
    };

    // Background: poll the broker roster, reconcile per-pane upstream tasks.
    tokio::spawn(fanout::roster_loop(state.clone()));
    // Background: tail the broker's bus log for the NOSTROMO-LINK rail.
    tokio::spawn(bus::bus_loop(state.clone()));

    let app = build_router(state.clone());

    let listener = tokio::net::TcpListener::bind(bind)
        .await
        .with_context(|| format!("binding {bind}"))?;

    tracing::info!(
        "NOSTROMO bridge listening on http://{bind}  (broker: {}, user: {})",
        state.broker_http,
        state.creds.user
    );

    axum::serve(
        listener,
        app.into_make_service_with_connect_info::<SocketAddr>(),
    )
        .with_graceful_shutdown(async {
            let _ = tokio::signal::ctrl_c().await;
            tracing::info!("shutdown signal received");
        })
        .await?;
    Ok(())
}

fn build_router(state: AppState) -> Router {
    // Cookie-protected surface: the API + the browser WS.
    let protected = Router::new()
        .route("/api/panes", get(api_panes))
        // Read-only proxied GET routes (S4.4 / H10).
        .route("/api/identity", get(api_identity))
        .route("/api/summary", get(api_summary))
        .route("/api/usage", get(api_usage))
        .route("/api/slots", get(api_slots))
        .route("/api/panes/:id/scrollback", get(api_scrollback))
        .route("/api/panes/:id/input", post(proxy_input))
        .route("/api/panes/:id/control", post(proxy_control))
        .route("/ws", get(fanout::browser_ws))
        .route_layer(middleware::from_fn_with_state(
            state.clone(),
            auth::require_session,
        ));

    // Public surface: health, the login gate, static assets, and `/` (which
    // redirects to /login when there's no valid session).
    Router::new()
        .route("/healthz", get(healthz))
        .route("/login", get(login_page).post(auth::login))
        .route("/logout", post(auth::logout))
        .route("/", get(index_page))
        .route("/assets/*path", get(asset))
        .merge(protected)
        .with_state(state)
}

async fn healthz(State(state): State<AppState>) -> impl IntoResponse {
    Json(serde_json::json!({
        "ok": true,
        "panes": state.hubs.len(),
        "started_at_ms": state.started_at_ms,
    }))
}

/// `/` — serve the console if authenticated, else bounce to the login gate.
async fn index_page(State(state): State<AppState>, headers: axum::http::HeaderMap) -> Response {
    if auth::session_user(&state, &headers).is_some() {
        serve_embedded("index.html", "text/html; charset=utf-8")
    } else {
        Redirect::to("/login").into_response()
    }
}

async fn login_page() -> Response {
    serve_embedded("login.html", "text/html; charset=utf-8")
}

async fn asset(Path(path): Path<String>) -> Response {
    let full = format!("assets/{path}");
    match Assets::get(&full) {
        Some(content) => {
            let mime = mime_guess::from_path(&path).first_or_octet_stream();
            (
                [(header::CONTENT_TYPE, mime.as_ref())],
                content.data.into_owned(),
            )
                .into_response()
        }
        None => StatusCode::NOT_FOUND.into_response(),
    }
}

fn serve_embedded(name: &str, content_type: &'static str) -> Response {
    match Assets::get(name) {
        Some(content) => (
            [(header::CONTENT_TYPE, content_type)],
            content.data.into_owned(),
        )
            .into_response(),
        None => (StatusCode::INTERNAL_SERVER_ERROR, "asset missing").into_response(),
    }
}

// ----- input / control proxy ---------------------------------------------

async fn proxy_input(
    State(state): State<AppState>,
    Path(id): Path<String>,
    Json(mut body): Json<serde_json::Value>,
) -> Response {
    // Answering a controller pane's picker needs the broker's allow_controller
    // opt-in. The bridge sets it automatically when the target is a controller;
    // workers never get it (default false), so the standard guards still apply.
    if state.role_of(&id).as_deref() == Some("controller") {
        body["allow_controller"] = serde_json::Value::Bool(true);
    }
    broker::proxy_post(&state, &format!("/panes/{id}/input"), body).await
}

async fn proxy_control(
    State(state): State<AppState>,
    Path(id): Path<String>,
    Json(mut body): Json<serde_json::Value>,
) -> Response {
    if state.role_of(&id).as_deref() == Some("controller") {
        body["allow_controller"] = serde_json::Value::Bool(true);
    }
    broker::proxy_post(&state, &format!("/panes/{id}/control"), body).await
}

async fn api_panes(State(state): State<AppState>) -> Json<Vec<fanout::PaneSummary>> {
    Json(state.roster.load().as_ref().clone())
}

// ----- read-only proxied GET routes (S4.4 / H10) -------------------------
// All behind require_session; read-only, so `view` scope may read them (the
// scope gate that 403s the WRITE path is S4.2, held until w1's pairing lands).
// identity / summary / slots / scrollback are relayed verbatim; usage is
// transformed to derived-numbers-only first (it carries the account uuid + email).

async fn api_identity(State(state): State<AppState>) -> Response {
    broker::proxy_get(&state, "/identity").await
}

async fn api_summary(State(state): State<AppState>) -> Response {
    broker::proxy_get(&state, "/summary").await
}

async fn api_slots(State(state): State<AppState>) -> Response {
    broker::proxy_get(&state, "/slots").await
}

async fn api_scrollback(State(state): State<AppState>, Path(id): Path<String>) -> Response {
    broker::proxy_get(&state, &format!("/panes/{id}/scrollback")).await
}

/// `/api/usage` — derived numbers only (H10). The broker's `/usage` is
/// secret-free but carries the account uuid (`account_key`) and the operator's
/// email; strip both before serving to the console (which is reachable over WG).
async fn api_usage(State(state): State<AppState>) -> Response {
    match broker::get_json(&state, "/usage").await {
        Ok(raw) => Json(derive_usage(&raw)).into_response(),
        Err(e) => (
            StatusCode::BAD_GATEWAY,
            Json(json!({ "error": format!("broker unreachable: {e}") })),
        )
            .into_response(),
    }
}

/// Project the broker `/usage` document to derived-numbers-only: drop
/// `account_key` (the account uuid) and `email` (operator PII) from every
/// account; keep the utilization windows, label, subscription and status.
fn derive_usage(raw: &serde_json::Value) -> serde_json::Value {
    let accounts: Vec<serde_json::Value> = raw
        .get("accounts")
        .and_then(|a| a.as_array())
        .map(|arr| {
            arr.iter()
                .map(|a| {
                    json!({
                        "label": a.get("label"),
                        "five_hour": a.get("five_hour"),
                        "seven_day": a.get("seven_day"),
                        "subscription_type": a.get("subscription_type"),
                        "is_active": a.get("is_active"),
                        "auto_enabled": a.get("auto_enabled"),
                        "updated_at_ms": a.get("updated_at_ms"),
                        "state": a.get("state"),
                    })
                })
                .collect()
        })
        .unwrap_or_default();
    json!({ "autoswap": raw.get("autoswap").cloned().unwrap_or(json!(false)), "accounts": accounts })
}

impl AppState {
    pub fn role_of(&self, pane_id: &str) -> Option<String> {
        self.roster
            .load()
            .iter()
            .find(|p| p.id == pane_id)
            .map(|p| p.role.clone())
    }
}

fn observer_term_dir() -> anyhow::Result<PathBuf> {
    if let Ok(p) = std::env::var("NOSTROMO_REVIEW_OBSERVER_TERM_DIR") {
        return Ok(PathBuf::from(p));
    }
    let home = std::env::var_os("HOME").context("HOME unset")?;
    Ok(PathBuf::from(home).join(".nostromo-review-term"))
}

fn load_broker_token() -> anyhow::Result<String> {
    let dir = observer_term_dir()?;
    let path = dir.join("token");
    let token = std::fs::read_to_string(&path)
        .with_context(|| format!("read {}", path.display()))?
        .trim()
        .to_string();
    anyhow::ensure!(!token.is_empty(), "broker token file is empty");
    Ok(token)
}

fn init_tracing() {
    use tracing_subscriber::EnvFilter;
    let filter = EnvFilter::try_from_default_env()
        .unwrap_or_else(|_| EnvFilter::new("info,bridge=debug"));
    tracing_subscriber::fmt()
        .with_env_filter(filter)
        .with_target(false)
        .init();
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn derive_usage_strips_uuid_and_email_keeps_derived() {
        // The broker /usage carries the account uuid (account_key) and the
        // operator's email; H10 says the console gets derived numbers only.
        let raw = json!({
            "autoswap": true,
            "accounts": [{
                "account_key": "a1b2-account-uuid",
                "label": "captain",
                "email": "captain@example.com",
                "five_hour": {"utilization": 41.0, "resets_at_ms": 1234},
                "seven_day": {"utilization": 63.0, "resets_at_ms": 5678},
                "subscription_type": "max",
                "is_active": true,
                "auto_enabled": true,
                "updated_at_ms": 999,
                "state": "fresh"
            }]
        });
        let out = derive_usage(&raw);
        assert_eq!(out["autoswap"], true);
        let a = &out["accounts"][0];
        // Sensitive fields must be GONE.
        assert!(
            a.get("account_key").is_none(),
            "account uuid must be stripped"
        );
        assert!(a.get("email").is_none(), "operator email must be stripped");
        // Derived numbers + labels kept.
        assert_eq!(a["label"], "captain");
        assert_eq!(a["five_hour"]["utilization"], 41.0);
        assert_eq!(a["seven_day"]["utilization"], 63.0);
        assert_eq!(a["subscription_type"], "max");
        assert_eq!(a["is_active"], true);
        assert_eq!(a["state"], "fresh");
    }

    #[test]
    fn derive_usage_tolerates_missing_fields() {
        let out = derive_usage(&json!({}));
        assert_eq!(out["autoswap"], false);
        assert_eq!(out["accounts"], json!([]));
        // An account missing the sensitive fields still yields no uuid/email keys.
        let out2 = derive_usage(&json!({"accounts": [{"label": "x"}]}));
        assert!(out2["accounts"][0].get("account_key").is_none());
        assert_eq!(out2["accounts"][0]["label"], "x");
    }
}
