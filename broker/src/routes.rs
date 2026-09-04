//! HTTP routes.

use crate::audit::{blake3_hex, AuditKind, AuditRow};
use crate::auth::bearer_and_host;
use crate::error::{AppError, AppResult};
use crate::layout::{plan_apply, GeometryReply};
use crate::mcp::TermBroker;
use crate::registry::{check_send_guards, PaneId, PaneState, Role, ServerToTerm};
use crate::state::AppState;
use crate::time_util::now_millis;
use crate::ws::{observe_handler, ws_handler};

use axum::{
    extract::{Path, Query, State},
    http::{HeaderMap, StatusCode},
    middleware,
    response::IntoResponse,
    routing::{delete, get, post},
    Json, Router,
};
use sha2::{Digest, Sha256};
use rand::RngCore;
use rmcp::transport::streamable_http_server::{
    session::local::LocalSessionManager, StreamableHttpServerConfig, StreamableHttpService,
};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::sync::atomic::Ordering;
use std::sync::Arc;

pub fn build_router(state: AppState) -> Router {
    // MCP service is a tower::Service. Wrap in same bearer + Host middleware
    // via the authed router below.
    let mcp_state = state.clone();

    // rmcp default SessionConfig.keep_alive is 300 s (5 minutes). That's
    // shorter than `/super-tick`'s 10-minute worst-case runtime, so the
    // session gets killed mid-/super-tick and the next `/tick` lands a
    // "Session not found" error. Bump to 1 hour: covers /super-tick with
    // generous margin and aligns with the hourly /super-tick loop interval.
    // Side effect: dead clients linger up to 1 h in broker memory before
    // GC. For single-user local setup this is negligible (a few KB per
    // dead session).
    let session_manager = {
        let mut mgr = LocalSessionManager::default();
        mgr.session_config.keep_alive = Some(std::time::Duration::from_secs(3600));
        mgr
    };

    let mcp_service = StreamableHttpService::new(
        move || Ok(TermBroker::new(mcp_state.clone())),
        session_manager.into(),
        StreamableHttpServerConfig::default(),
    );

    // Routes that DO require auth.
    let authed = Router::new()
        .route("/panes/register", post(panes_register))
        .route("/panes/reconnect", post(panes_reconnect))
        .route("/panes", get(panes_list))
        .route("/panes/:id", get(pane_get))
        .route("/panes/:id/screen", get(pane_screen))
        .route("/panes/:id/scrollback", get(pane_scrollback))
        .route("/panes/:id/input", post(pane_input))
        .route("/panes/:id/control", post(pane_control))
        .route("/panes/:id/paused", post(pane_paused))
        .route("/panes/:id/visible", post(pane_visible))
        .route("/panes/:id/topic", post(pane_topic))
        .route("/panes/:id/ws", get(ws_handler))
        .route("/panes/:id/output", get(observe_handler))
        .route("/layouts", get(layouts_list))
        .route("/layouts/:name/save", post(layout_save))
        .route("/layouts/:name/apply", post(layout_apply))
        .route("/layouts/:name", delete(layout_delete))
        .route("/usage", get(usage_get))
        .route("/usage/swap", post(usage_swap))
        .route("/usage/autoswap", post(usage_autoswap))
        .route("/slots", get(slots_list).put(slots_set))
        .route("/identity", get(identity_get))
        .route("/summary", get(summary_get))
        .route("/questions", get(questions_since))
        .route("/questions/:id/answer", post(question_answer))
        .route("/slack/raw", get(slack_raw))
        .route("/spawn", post(pane_spawn))
        .nest_service("/mcp", mcp_service)
        .route_layer(middleware::from_fn_with_state(
            state.clone(),
            bearer_and_host,
        ));

    // Pairing routes (H3): behind a Host-only middleware (no broker bearer), each
    // handler enforces its OWN caller-class token — mint token for the widen
    // routes, bridge token for consume/active, the broker bearer for list/delete.
    // So mint/consume REJECT the broker bearer the controller pane holds (G-3).
    let pairing = Router::new()
        .route("/pairing", get(pairing_list))
        .route("/pairing/keys", post(pairing_mint))
        .route("/pairing/keys/:kid", delete(pairing_revoke_code))
        .route("/pairing/consume", post(pairing_consume))
        .route("/pairing/control-window", post(pairing_control_window))
        .route("/pairing/clients/active", get(pairing_clients_active))
        .route("/pairing/clients/:id/renew", post(pairing_renew))
        .route("/pairing/clients/:id", delete(pairing_revoke_client))
        .route("/bridge/announce", post(bridge_announce))
        .route_layer(middleware::from_fn(crate::auth::host_only));

    // Public health endpoint (no auth).
    Router::new()
        .route("/healthz", get(healthz))
        .merge(authed)
        .merge(pairing)
        .with_state(state)
}

/// Public health probe — no auth.
async fn healthz(State(state): State<AppState>) -> impl IntoResponse {
    let active = state
        .registry
        .active_controller()
        .map(|p| p.pane_id.to_string());
    Json(json!({
        "ok": true,
        "panes": state.registry.iter().count(),
        "active_controller_pane_id": active,
        "started_at_ms": state.started_at_ms,
        // Flag Bridge (H1): identity fingerprints so a probe can tell ships apart
        // without auth (the full document is behind bearer+host at /identity).
        "instance_id": crate::identity::instance_id().to_string(),
        "version": crate::identity::version(),
    }))
}

/// `GET /identity` (bearer + host) — the `nostromo.identity/1` document the Flag
/// Bridge uses to tell one ship from another (MASTER_PLAN H1 / §9.6.1). Machine
/// facts from `identity::machine_facts_json`, plus the live XO pane state, slot
/// capacity + connected Crew count, Slack availability and `now_ms`.
async fn identity_get(State(state): State<AppState>) -> Json<Value> {
    let mut v = crate::identity::machine_facts_json();
    let obj = v.as_object_mut().expect("identity is a JSON object");

    let xo = state.registry.active_controller();
    obj.insert(
        "xo".to_string(),
        json!({
            "present": xo.is_some(),
            "pane_id": xo.as_ref().map(|p| p.pane_id.to_string()),
            "ready": xo.as_ref().map(|p| p.ready.load(std::sync::atomic::Ordering::Relaxed)),
        }),
    );

    let workers_connected = state
        .registry
        .iter()
        .filter(|p| p.role == crate::registry::Role::Worker)
        .count();
    let capacity = state.slots.lock().await.capacity();
    obj.insert(
        "slots".to_string(),
        json!({ "capacity": capacity, "workers_connected": workers_connected }),
    );

    obj.insert("slack_enabled".to_string(), json!(state.slack.enabled()));
    obj.insert("now_ms".to_string(), json!(crate::time_util::now_millis()));
    // Console TLS identity (H2): the SPKI pin + fingerprint phrase the console
    // verifies against the pin in the Docking Code. `null` if unavailable. Merge
    // in the bridge's announced endpoint (H4): advertised / tls / version.
    let mut console = crate::identity::console_json();
    if let Some(cobj) = console.as_object_mut() {
        let announce = state.console_announce.load_full();
        if let Some(aobj) = announce.as_object() {
            if let Some(v) = aobj.get("advertised_addr") {
                cobj.insert("advertised".to_string(), v.clone());
            }
            if let Some(v) = aobj.get("tls") {
                cobj.insert("tls".to_string(), v.clone());
            }
            if let Some(v) = aobj.get("version") {
                cobj.insert("version".to_string(), v.clone());
            }
        }
    }
    obj.insert("console".to_string(), console);
    Json(v)
}

/// `GET /summary` (bearer + host) — the ship's Mission summary
/// (`nostromo.harness-summary/1`, H5). Returns the stored document verbatim, or
/// `{schema, reported:false}` when no `/tick` has reported one yet (so a new
/// broker with old skills renders "XO has not reported yet", never a blank).
async fn summary_get(State(state): State<AppState>) -> Json<Value> {
    let cur = state.harness_summary.load_full();
    if cur.is_null() {
        Json(json!({ "schema": crate::summary::SUMMARY_SCHEMA, "reported": false }))
    } else {
        Json((*cur).clone())
    }
}

#[derive(Debug, Deserialize)]
struct QuestionsSinceQuery {
    #[serde(default)]
    since: u64,
}

/// `GET /questions?since=<seq>` (bearer+host) — the Fleet-Inbox delta feed the
/// bridge polls each second to fan out `question{opened|answered|acked|…}` (H16/H17).
/// Returns questions whose seq advanced past `since`, plus the store's current seq.
async fn questions_since(
    State(state): State<AppState>,
    Query(q): Query<QuestionsSinceQuery>,
) -> Json<Value> {
    let store = state.questions.lock().await;
    let items: Vec<Value> = store
        .since(q.since)
        .iter()
        .map(|q| serde_json::to_value(q).unwrap_or(Value::Null))
        .collect();
    Json(json!({ "ok": true, "questions": items, "seq": store.seq }))
}

#[derive(Debug, Deserialize)]
struct AnswerBody {
    text: String,
    #[serde(default)]
    option_key: Option<u8>,
    /// Provenance the BRIDGE stamps server-side (`console:<label>` / `slack:<user>`).
    /// H9/S4 hardens this to be set from the authenticated peer, dropping any
    /// client-supplied value; today the broker trusts the bridge's stamp.
    #[serde(default)]
    by: Option<String>,
}

/// `POST /questions/:id/answer` — the console/Slack answer path, proxied by the
/// bridge which stamps a human `by` (§9.6.1). Precedence (second answer refused,
/// withdrawn refuses answer) is enforced in the store.
async fn question_answer(
    State(state): State<AppState>,
    Path(id): Path<String>,
    Json(body): Json<AnswerBody>,
) -> Json<Value> {
    let now = now_millis();
    let by = body.by.unwrap_or_else(|| "console".to_string());
    let mut store = state.questions.lock().await;
    match store.answer(&id, &body.text, body.option_key, &by, now) {
        Ok(()) => {
            let _ = store.save();
            Json(json!({ "ok": true, "id": id }))
        }
        Err(e) => Json(json!({ "ok": false, "error": e })),
    }
}

#[derive(Debug, Deserialize)]
struct SlackRawQuery {
    channel: String,
    #[serde(default)]
    since: Option<String>,
}

/// `GET /slack/raw?channel=&since=` (bearer+host) — raw Slack history via the
/// broker's own token, so `bin/slack-corpus-merge.py` reads it from one endpoint
/// instead of a second Slack poll (§9.6.2).
async fn slack_raw(
    State(state): State<AppState>,
    Query(q): Query<SlackRawQuery>,
) -> Json<Value> {
    match state.slack.history(&q.channel, q.since.as_deref(), 100).await {
        Ok(v) => Json(v),
        Err(e) => Json(json!({ "ok": false, "error": e })),
    }
}

// ----- /pairing (H3, caller-class auth) + /bridge/announce (H4) -------------

use crate::pairing::{ConsumeError, Scope};

#[derive(Debug, Deserialize)]
struct AnnounceBody {
    /// The console endpoint the bridge serves — `ip:port` (preferred) or `ip`.
    advertised_addr: String,
    #[serde(default)]
    version: String,
    #[serde(default)]
    tls: bool,
}

/// `POST /bridge/announce` (bridge token, H4) — the bridge reports its advertised
/// console endpoint at start. Reflected at `/identity.console.{advertised,tls,version}`
/// and used by the mint to point the Docking Code at the real endpoint (the mint
/// refuses `tls:false` or a loopback address).
async fn bridge_announce(
    State(state): State<AppState>,
    headers: HeaderMap,
    Json(body): Json<AnnounceBody>,
) -> Result<Json<Value>, AppError> {
    require_token(&headers, &state.bridge_token)?;
    let adv = body.advertised_addr.trim();
    if adv.parse::<std::net::SocketAddr>().is_err() && adv.parse::<std::net::IpAddr>().is_err() {
        return Ok(Json(json!({"ok": false, "error": "advertised_addr must be ip or ip:port"})));
    }
    state.console_announce.store(std::sync::Arc::new(json!({
        "advertised_addr": adv, "version": body.version, "tls": body.tls,
    })));
    Ok(Json(json!({"ok": true})))
}

/// Caller-class token gate — the pairing route's OWN token, not the broker bearer.
fn require_token(headers: &HeaderMap, token: &str) -> Result<(), AppError> {
    if crate::auth::bearer_matches(headers, token) {
        Ok(())
    } else {
        Err(AppError::Unauthorized)
    }
}

async fn audit_pairing(state: &AppState, kind: AuditKind, id: &str) {
    audit_pairing_as(state, kind, "pairing", id).await;
}

/// Audit a pairing op, tagging the caller class in `caller_addr` (e.g. the mint row
/// records `pairing:term` / `pairing:cli` so the console can attribute a code's origin
/// without the code/cred ever being logged — G-3).
async fn audit_pairing_as(state: &AppState, kind: AuditKind, caller: &'static str, id: &str) {
    state
        .audit
        .write(AuditRow {
            ts: String::new(),
            kind,
            caller_addr: caller,
            caller_pane_id: None,
            target_pane_id: None,
            role: None,
            payload_len: None,
            // The kid / client_id — NEVER the code or credential (G-3).
            payload_blake3: Some(blake3_hex(id.as_bytes())),
            guard_rejection: None,
        })
        .await;
}

fn bridge_port_from_env() -> Option<u16> {
    std::env::var("BRIDGE_BIND")
        .ok()
        .and_then(|b| b.rsplit(':').next().and_then(|p| p.trim().parse::<u16>().ok()))
        .or_else(|| std::env::var("BRIDGE_PORT").ok().and_then(|p| p.trim().parse().ok()))
}

/// Resolve the console endpoint `(addr, port)` for the Docking Code (§9.5, H4).
/// PREFERS the bridge's announced endpoint (`POST /bridge/announce`); refuses when
/// the bridge announced `tls:false` or a loopback address. Falls back to
/// `NOSTROMO_VPN_ADDR` + `BRIDGE_BIND`/`BRIDGE_PORT` when no announce is present.
/// (The mint-time self-connect SPKI check §9.5 lists is a later hardening; the
/// console's pin check on pair is the load-bearing boundary.)
fn resolve_console_endpoint(announce: &Value) -> Result<(std::net::IpAddr, u16), String> {
    if let Some(obj) = announce.as_object() {
        if let Some(adv) = obj.get("advertised_addr").and_then(|v| v.as_str()) {
            if !obj.get("tls").and_then(|v| v.as_bool()).unwrap_or(false) {
                return Err("bridge announced tls:false".to_string());
            }
            // advertised_addr may be "ip:port" or "ip" (+ BRIDGE_BIND port).
            let (ip, port) = if let Ok(sa) = adv.parse::<std::net::SocketAddr>() {
                (sa.ip(), Some(sa.port()))
            } else if let Ok(ip) = adv.parse::<std::net::IpAddr>() {
                (ip, bridge_port_from_env())
            } else {
                return Err("bridge advertised a malformed address".to_string());
            };
            if ip.is_loopback() || ip.is_unspecified() {
                return Err("bridge advertised a loopback address".to_string());
            }
            return match port {
                Some(p) => Ok((ip, p)),
                None => Err("bridge port unknown".to_string()),
            };
        }
    }
    // Interim fallback (no announce yet): NOSTROMO_VPN_ADDR + BRIDGE_BIND port.
    let addr: std::net::IpAddr = std::env::var("NOSTROMO_VPN_ADDR")
        .ok()
        .map(|s| s.trim().to_string())
        .filter(|s| !s.is_empty())
        .and_then(|s| s.parse().ok())
        .filter(|a: &std::net::IpAddr| !a.is_loopback() && !a.is_unspecified())
        .ok_or("no bridge announce and NOSTROMO_VPN_ADDR unset or loopback")?;
    let port = bridge_port_from_env().ok_or("bridge port unknown")?;
    Ok((addr, port))
}

const ENV_FIX: &str = "set BRIDGE_BIND=<wg-ip>:892N and BRIDGE_PASS in .env, then restart the bridge";

#[derive(Debug, Deserialize)]
struct MintBody {
    scope: Scope,
    #[serde(default)]
    label: String,
    #[serde(default)]
    validity_secs: Option<i64>,
    /// Who minted this code: `"term"` (panel, default) or `"cli"` (nostromo-dock).
    /// The broker can't infer it — both callers hold the same mint token — so the
    /// caller declares it (w3-flagged minted_via gap). Normalized in `mint()`.
    #[serde(default)]
    minted_via: Option<String>,
}

/// `POST /pairing/keys` (mint token) — mint a Docking Code. 16-byte CSPRNG cred,
/// store records only `sha256(cred)`; the nk1 code carries addr/port/pin/cred and
/// is returned ONCE to the term panel. Never logged (G-3).
async fn pairing_mint(
    State(state): State<AppState>,
    headers: HeaderMap,
    Json(body): Json<MintBody>,
) -> Result<Json<Value>, AppError> {
    require_token(&headers, &state.mint_token)?;
    let Some(ci) = crate::identity::console_identity() else {
        return Ok(Json(json!({"ok": false, "error": "console TLS identity unavailable"})));
    };
    let announce = state.console_announce.load_full();
    let (addr, port) = match resolve_console_endpoint(&announce) {
        Ok(v) => v,
        Err(e) => return Ok(Json(json!({"ok": false, "error": e, "fix": ENV_FIX}))),
    };
    let mut pin = [0u8; 12];
    if hex::decode_to_slice(ci.pin_hex.as_bytes(), &mut pin).is_err() {
        return Ok(Json(json!({"ok": false, "error": "bad console pin"})));
    }
    let mut cred = [0u8; 16];
    rand::thread_rng().fill_bytes(&mut cred);
    let cred_sha256 = hex::encode(Sha256::digest(cred));
    let scope = body.scope;
    let now = now_millis();
    let validity = body.validity_secs.unwrap_or(crate::pairing::UNBOUND_DEFAULT_SECS);
    // Normalize to {term, cli}; the store enforces this too, but resolve here so the
    // audit caller_addr + the response echo the canonical value.
    let minted_via = if body.minted_via.as_deref() == Some("cli") { "cli" } else { "term" };
    let kid = {
        // Atomic: mutate a clone, persist it, and only commit into the live store
        // on save success — so a persist failure never leaves an un-persisted code
        // that the bridge would authorize (adversarial review S3.2c).
        let mut store = state.pairing.lock().await;
        let mut trial = store.clone();
        let kid = trial.mint(&cred_sha256, scope, &body.label, validity, now, minted_via);
        if trial.save().is_err() {
            return Ok(Json(json!({"ok": false, "error": "persist failed"})));
        }
        *store = trial;
        kid
    };
    let code = nostromo_wire::encode(&nostromo_wire::DockingCode {
        addr,
        port,
        ctrl_hint: matches!(scope, Scope::Control | Scope::Xo),
        xo_hint: matches!(scope, Scope::Xo),
        pin,
        cred,
    });
    let mint_caller = if minted_via == "cli" { "pairing:cli" } else { "pairing:term" };
    audit_pairing_as(&state, AuditKind::PairingMint, mint_caller, &kid).await;
    Ok(Json(json!({
        "ok": true, "code": code, "kid": kid, "scope": scope,
        "minted_via": minted_via,
        "fingerprint_phrase": ci.fingerprint_phrase,
    })))
}

#[derive(Debug, Deserialize)]
struct ConsumeBody {
    /// The 16-byte credential as hex (the console decoded it from the nk1 code).
    cred: String,
    client_id: String,
    #[serde(default)]
    client_label: String,
    /// The console's source IP, stamped by the bridge (first-use binding record).
    #[serde(default)]
    source_ip: Option<String>,
}

/// `POST /pairing/consume` (bridge token) — first-use binding. 503 on persist
/// failure (never a 200 the disk didn't keep). 410/403/401 per §9.5.
async fn pairing_consume(
    State(state): State<AppState>,
    headers: HeaderMap,
    Json(body): Json<ConsumeBody>,
) -> (StatusCode, Json<Value>) {
    if require_token(&headers, &state.bridge_token).is_err() {
        return (StatusCode::UNAUTHORIZED, Json(json!({"ok": false, "error": "unauthorized"})));
    }
    let cred_bytes = match hex::decode(body.cred.trim()) {
        Ok(b) => b,
        Err(_) => return (StatusCode::BAD_REQUEST, Json(json!({"ok": false, "error": "bad cred"}))),
    };
    let cred_sha256 = hex::encode(Sha256::digest(&cred_bytes));
    let now = now_millis();
    let outcome = {
        // Atomic: bind on a clone, persist, commit only on save success — a 503
        // then truthfully means nothing was kept in memory OR on disk (no
        // split-brain where the bridge authorizes an un-persisted binding; S3.2c).
        let mut store = state.pairing.lock().await;
        let mut trial = store.clone();
        let r = trial.consume(&cred_sha256, &body.client_id, &body.client_label, body.source_ip.as_deref(), now);
        if r.is_ok() {
            if trial.save().is_err() {
                return (StatusCode::SERVICE_UNAVAILABLE, Json(json!({"ok": false, "error": "persist failed"})));
            }
            *store = trial;
        }
        r
    };
    match outcome {
        Ok(ok) => {
            audit_pairing(&state, AuditKind::PairingConsume, &ok.client_id).await;
            (
                StatusCode::OK,
                Json(json!({
                    "ok": true, "client_id": ok.client_id, "scope": ok.scope,
                    "expires_at": ok.expires_at, "first_bind": ok.first_bind,
                    "identity": crate::identity::machine_facts_json(),
                })),
            )
        }
        Err(ConsumeError::Expired) => (StatusCode::GONE, Json(json!({"ok": false, "error": "cred-expired"}))),
        Err(ConsumeError::BoundElsewhere) => (StatusCode::FORBIDDEN, Json(json!({"ok": false, "error": "cred-bound-elsewhere"}))),
        Err(ConsumeError::Revoked) => (StatusCode::UNAUTHORIZED, Json(json!({"ok": false, "error": "revoked"}))),
    }
}

/// `POST /pairing/clients/:id/renew` (mint token) — rotate the credential; never
/// a scope argument. Returns a fresh nk1 code.
async fn pairing_renew(
    State(state): State<AppState>,
    headers: HeaderMap,
    Path(id): Path<String>,
) -> Result<Json<Value>, AppError> {
    require_token(&headers, &state.mint_token)?;
    let Some(ci) = crate::identity::console_identity() else {
        return Ok(Json(json!({"ok": false, "error": "console TLS identity unavailable"})));
    };
    let announce = state.console_announce.load_full();
    let (addr, port) = match resolve_console_endpoint(&announce) {
        Ok(v) => v,
        Err(e) => return Ok(Json(json!({"ok": false, "error": e, "fix": ENV_FIX}))),
    };
    let mut pin = [0u8; 12];
    let _ = hex::decode_to_slice(ci.pin_hex.as_bytes(), &mut pin);
    let mut cred = [0u8; 16];
    rand::thread_rng().fill_bytes(&mut cred);
    let cred_sha256 = hex::encode(Sha256::digest(cred));
    let now = now_millis();
    let (scope, expires_at) = {
        let mut store = state.pairing.lock().await;
        let mut trial = store.clone();
        let scope = match trial.client(&id) {
            Some(c) => c.scope,
            None => return Ok(Json(json!({"ok": false, "error": "unknown-client"}))),
        };
        match trial.renew(&id, &cred_sha256, now) {
            Ok(exp) => {
                if trial.save().is_err() {
                    return Ok(Json(json!({"ok": false, "error": "persist failed"})));
                }
                *store = trial;
                (scope, exp)
            }
            Err(e) => return Ok(Json(json!({"ok": false, "error": e}))),
        }
    };
    let code = nostromo_wire::encode(&nostromo_wire::DockingCode {
        addr,
        port,
        ctrl_hint: matches!(scope, Scope::Control | Scope::Xo),
        xo_hint: matches!(scope, Scope::Xo),
        pin,
        cred,
    });
    audit_pairing(&state, AuditKind::PairingMint, &id).await;
    Ok(Json(json!({"ok": true, "code": code, "expires_at": expires_at})))
}

#[derive(Debug, Deserialize)]
struct ControlWindowBody {
    client_id: String,
    hours: i64,
}

/// `POST /pairing/control-window` (mint token) — open (`hours>0`) / close (`0`)
/// a client's control window.
async fn pairing_control_window(
    State(state): State<AppState>,
    headers: HeaderMap,
    Json(body): Json<ControlWindowBody>,
) -> Result<Json<Value>, AppError> {
    require_token(&headers, &state.mint_token)?;
    let now = now_millis();
    let mut store = state.pairing.lock().await;
    let mut trial = store.clone();
    match trial.set_control_window(&body.client_id, body.hours, now) {
        Ok(until) => {
            if trial.save().is_err() {
                return Ok(Json(json!({"ok": false, "error": "persist failed"})));
            }
            *store = trial;
            drop(store);
            audit_pairing(&state, AuditKind::ControlWindow, &body.client_id).await;
            Ok(Json(json!({"ok": true, "control_window_until": until})))
        }
        Err(e) => Ok(Json(json!({"ok": false, "error": e}))),
    }
}

/// `GET /pairing/clients/active` (bridge token) — the bridge's 1 Hz cache view.
async fn pairing_clients_active(
    State(state): State<AppState>,
    headers: HeaderMap,
) -> Result<Json<Value>, AppError> {
    require_token(&headers, &state.bridge_token)?;
    let store = state.pairing.lock().await;
    Ok(Json(json!({"ok": true, "clients": store.active_clients(now_millis())})))
}

/// `GET /pairing` (broker bearer) — the deny-direction inventory view (no cred).
async fn pairing_list(
    State(state): State<AppState>,
    headers: HeaderMap,
) -> Result<Json<Value>, AppError> {
    require_token(&headers, &state.token)?;
    let store = state.pairing.lock().await;
    let codes: Vec<Value> = store
        .codes
        .iter()
        .map(|c| json!({"kid": c.kid, "scope": c.scope, "label": c.label,
                        "unbound_until": c.unbound_until, "bound_client": c.bound_client,
                        "minted_via": c.minted_via}))
        .collect();
    let clients: Vec<Value> = store
        .clients
        .iter()
        .map(|c| json!({"client_id": c.client_id, "scope": c.scope, "label": c.label,
                        "expires_at": c.expires_at, "last_seen": c.last_seen, "last_ip": c.last_ip,
                        "revoked": c.revoked, "control_window_until": c.control_window_until}))
        .collect();
    Ok(Json(json!({"ok": true, "codes": codes, "clients": clients})))
}

/// `DELETE /pairing/keys/:kid` (broker bearer) — revoke a code (+ its bound client).
async fn pairing_revoke_code(
    State(state): State<AppState>,
    headers: HeaderMap,
    Path(kid): Path<String>,
) -> Result<Json<Value>, AppError> {
    require_token(&headers, &state.token)?;
    let removed = {
        let mut store = state.pairing.lock().await;
        let mut trial = store.clone();
        let r = trial.revoke_code(&kid);
        // A revoke MUST persist — else a restart un-revokes it (S3.2c).
        if trial.save().is_err() {
            return Ok(Json(json!({"ok": false, "error": "persist failed"})));
        }
        *store = trial;
        r
    };
    audit_pairing(&state, AuditKind::PairingRevoke, &kid).await;
    Ok(Json(json!({"ok": removed, "kid": kid})))
}

/// `DELETE /pairing/clients/:id` (broker bearer) — revoke a paired console (401
/// within 2 s once the bridge's 1 Hz cache drops it).
async fn pairing_revoke_client(
    State(state): State<AppState>,
    headers: HeaderMap,
    Path(id): Path<String>,
) -> Result<Json<Value>, AppError> {
    require_token(&headers, &state.token)?;
    let removed = {
        let mut store = state.pairing.lock().await;
        let mut trial = store.clone();
        let r = trial.revoke_client(&id);
        if trial.save().is_err() {
            return Ok(Json(json!({"ok": false, "error": "persist failed"})));
        }
        *store = trial;
        r
    };
    audit_pairing(&state, AuditKind::PairingRevoke, &id).await;
    Ok(Json(json!({"ok": removed, "client_id": id})))
}

#[cfg(test)]
mod pairing_route_tests {
    use super::*;

    // Building the full router must not panic on a route conflict (the
    // static `/pairing/clients/active` vs param `/pairing/clients/:id`).
    #[tokio::test]
    async fn router_builds_without_route_conflict() {
        let _ = build_router(crate::state::AppState::for_test());
    }

    #[test]
    fn resolve_endpoint_prefers_announce_and_refuses_bad() {
        // A bridge-announced ip:port with tls is used verbatim.
        let a = json!({"advertised_addr": "192.0.2.50:8921", "tls": true, "version": "x"});
        assert_eq!(
            resolve_console_endpoint(&a).unwrap(),
            ("192.0.2.50".parse::<std::net::IpAddr>().unwrap(), 8921u16)
        );
        // tls:false is refused.
        let b = json!({"advertised_addr": "192.0.2.50:8921", "tls": false});
        assert!(resolve_console_endpoint(&b).unwrap_err().contains("tls"));
        // A loopback advertised address is refused.
        let c = json!({"advertised_addr": "127.0.0.1:8921", "tls": true});
        assert!(resolve_console_endpoint(&c).unwrap_err().contains("loopback"));
    }
}

// ----- /panes/register ----------------------------------------------------

#[derive(Debug, Deserialize)]
struct RegisterBody {
    label: String,
    cwd: String,
    cols: u16,
    rows: u16,
    role: Role,
    /// C2b (Model A): this worker runs headless (stream-json). Optional for
    /// backward compat — pty panes omit it.
    #[serde(default)]
    headless: bool,
}

#[derive(Debug, Serialize)]
struct RegisterResponse {
    pane_id: String,
    reconnect_token: String,
}

async fn panes_register(
    State(state): State<AppState>,
    Json(body): Json<RegisterBody>,
) -> AppResult<Json<RegisterResponse>> {
    let mut tok = [0u8; 32];
    rand::thread_rng().fill_bytes(&mut tok);
    let reconnect_token = hex::encode(tok);

    let pane = PaneState::new(
        body.role,
        body.label,
        body.cwd,
        body.cols,
        body.rows,
        reconnect_token.clone(),
    );
    pane.headless.store(body.headless, Ordering::Relaxed); // C2b
    let pane_id = pane.pane_id;
    state.registry.insert(pane.clone());

    state
        .audit
        .write(AuditRow {
            ts: String::new(),
            kind: AuditKind::Register,
            caller_addr: "127.0.0.1",
            caller_pane_id: None,
            target_pane_id: Some(&pane_id.to_string()),
            role: Some(role_str(body.role)),
            payload_len: None,
            payload_blake3: None,
            guard_rejection: None,
        })
        .await;

    Ok(Json(RegisterResponse {
        pane_id: pane_id.to_string(),
        reconnect_token,
    }))
}

// ----- /panes/reconnect ---------------------------------------------------

#[derive(Debug, Deserialize)]
struct ReconnectBody {
    reconnect_token: String,
}

#[derive(Debug, Serialize)]
struct ReconnectResponse {
    pane_id: String,
}

async fn panes_reconnect(
    State(state): State<AppState>,
    Json(body): Json<ReconnectBody>,
) -> AppResult<Json<ReconnectResponse>> {
    let pane = state
        .registry
        .find_by_reconnect_token(&body.reconnect_token)
        .ok_or(AppError::PaneNotFound)?;
    // Reset the disconnected marker; the WS upgrade will fully revive it.
    pane.disconnected_at_ms.store(0, Ordering::Relaxed);
    state
        .audit
        .write(AuditRow {
            ts: String::new(),
            kind: AuditKind::Reconnect,
            caller_addr: "127.0.0.1",
            caller_pane_id: None,
            target_pane_id: Some(&pane.pane_id.to_string()),
            role: Some(role_str(pane.role)),
            payload_len: None,
            payload_blake3: None,
            guard_rejection: None,
        })
        .await;
    Ok(Json(ReconnectResponse {
        pane_id: pane.pane_id.to_string(),
    }))
}

// ----- /panes (list) ------------------------------------------------------

#[derive(Debug, Deserialize)]
struct ListQuery {
    role: Option<String>,
}

async fn panes_list(State(state): State<AppState>, Query(q): Query<ListQuery>) -> Json<Value> {
    let filter = q.role.as_deref().and_then(|s| match s {
        "worker" => Some(Role::Worker),
        "controller" => Some(Role::Controller),
        "all" => None,
        _ => None,
    });
    // When role param is absent we list everything; when "all" same; when
    // specific, filter.
    let panes = if q.role.is_none() || matches!(q.role.as_deref(), Some("all")) {
        state.registry.list_with_role(None)
    } else {
        state.registry.list_with_role(filter)
    };
    let mut arr: Vec<Value> = Vec::with_capacity(panes.len());
    for p in &panes {
        arr.push(pane_summary_with_state(p).await);
    }
    Json(Value::Array(arr))
}

// ----- /panes/:id ---------------------------------------------------------

async fn pane_get(State(state): State<AppState>, Path(id): Path<String>) -> AppResult<Json<Value>> {
    let pane = resolve_pane(&state, &id)?;
    Ok(Json(pane_summary_with_state(&pane).await))
}

// ----- /panes/:id/screen --------------------------------------------------

async fn pane_screen(
    State(state): State<AppState>,
    Path(id): Path<String>,
) -> AppResult<Json<Value>> {
    let pane = resolve_pane(&state, &id)?;
    // C2b: a headless pane's "screen" is a transcript rendered from the shipped
    // NDJSON, not a pty screen.
    let text = if pane.headless.load(Ordering::Relaxed) {
        crate::headless::transcript_from_pane(&pane).await
    } else {
        pane.screen_text.lock().await.clone()
    };
    Ok(Json(json!({
        "pane_id": pane.pane_id.to_string(),
        "cols": pane.cols.load(Ordering::Relaxed),
        "rows": pane.rows.load(Ordering::Relaxed),
        "text": text,
    })))
}

// ----- /panes/:id/scrollback ----------------------------------------------

#[derive(Debug, Deserialize)]
struct ScrollbackQuery {
    lines: Option<usize>,
}

async fn pane_scrollback(
    State(state): State<AppState>,
    Path(id): Path<String>,
    Query(q): Query<ScrollbackQuery>,
) -> AppResult<Json<Value>> {
    let pane = resolve_pane(&state, &id)?;
    let want = q.lines.unwrap_or(200);
    let ring = pane.ring_text.lock().await;
    let total = ring.len();
    let text = ring
        .last_n(want)
        .into_iter()
        .cloned()
        .collect::<Vec<_>>()
        .join("\n");
    Ok(Json(json!({
        "pane_id": pane.pane_id.to_string(),
        "text": text,
        "total_lines_available": total,
    })))
}

// ----- /panes/:id/input ---------------------------------------------------

#[derive(Debug, Deserialize)]
struct InputBody {
    text: String,
    #[serde(default = "default_true")]
    press_enter: bool,
    /// Opt-in: permit sending to a controller pane (answering its picker from an
    /// operator/watchdog session). Bypasses the role guard AND `paused` (see
    /// `registry.rs::check_send_guards` steps 1 and 3); `user_active` / `ready`
    /// still apply. Default false — the orchestration loop (via MCP) never sets
    /// this, so it still cannot inject into a controller.
    #[serde(default)]
    allow_controller: bool,
}

fn default_true() -> bool {
    true
}

async fn pane_input(
    State(state): State<AppState>,
    Path(id): Path<String>,
    Json(body): Json<InputBody>,
) -> AppResult<Json<Value>> {
    let pane = resolve_pane(&state, &id)?;

    if let Err(g) = check_send_guards(&state.registry, &pane, None, body.allow_controller) {
        state
            .audit
            .write(AuditRow {
                ts: String::new(),
                kind: AuditKind::GuardRejection,
                caller_addr: "127.0.0.1",
                caller_pane_id: None,
                target_pane_id: Some(&pane.pane_id.to_string()),
                role: Some(role_str(pane.role)),
                payload_len: Some(body.text.len()),
                payload_blake3: Some(blake3_hex(body.text.as_bytes())),
                guard_rejection: Some(&g.to_string()),
            })
            .await;
        return Err(AppError::Guard(g));
    }

    let payload = body.text.clone();
    let payload_hash = blake3_hex(payload.as_bytes());
    let payload_len = payload.len();
    let feed_text = body.text.clone();
    let target_label = pane.label.clone();

    pane.try_send(ServerToTerm::Input {
        text: body.text,
        press_enter: body.press_enter,
    })
    .map_err(|_| AppError::PaneGone)?;

    pane.bump_activity();

    state
        .audit
        .write(AuditRow {
            ts: String::new(),
            kind: AuditKind::SendInput,
            caller_addr: "127.0.0.1",
            caller_pane_id: None,
            target_pane_id: Some(&pane.pane_id.to_string()),
            role: Some(role_str(pane.role)),
            payload_len: Some(payload_len),
            payload_blake3: Some(payload_hash),
            guard_rejection: None,
        })
        .await;

    // Surface the nudge in the NOSTROMO-LINK traffic log (parity with MCP send_input).
    let from = state
        .registry
        .active_controller()
        .map(|c| c.label.clone())
        .unwrap_or_else(|| "controller".into());
    crate::bus::record_injection(&state, from, "nudge".into(), feed_text, target_label).await;

    Ok(Json(json!({ "ok": true, "bytes_written": payload_len })))
}

// ----- /panes/:id/control -------------------------------------------------

#[derive(Debug, Deserialize)]
struct ControlBody {
    key: String,
    /// Opt-in: permit sending to a controller pane (e.g. Enter to select the
    /// highlighted option in its picker). Bypasses the role guard AND `paused`
    /// (see `registry.rs::check_send_guards` steps 1 and 3); `user_active` /
    /// `ready` still apply. Default false.
    #[serde(default)]
    allow_controller: bool,
}

async fn pane_control(
    State(state): State<AppState>,
    Path(id): Path<String>,
    Json(body): Json<ControlBody>,
) -> AppResult<Json<Value>> {
    let pane = resolve_pane(&state, &id)?;

    if let Err(g) = check_send_guards(&state.registry, &pane, None, body.allow_controller) {
        state
            .audit
            .write(AuditRow {
                ts: String::new(),
                kind: AuditKind::GuardRejection,
                caller_addr: "127.0.0.1",
                caller_pane_id: None,
                target_pane_id: Some(&pane.pane_id.to_string()),
                role: Some(role_str(pane.role)),
                payload_len: None,
                payload_blake3: None,
                guard_rejection: Some(&g.to_string()),
            })
            .await;
        return Err(AppError::Guard(g));
    }

    let key = body.key.clone();
    pane.try_send(ServerToTerm::Control { key: body.key })
        .map_err(|_| AppError::PaneGone)?;
    pane.bump_activity();

    state
        .audit
        .write(AuditRow {
            ts: String::new(),
            kind: AuditKind::SendControl,
            caller_addr: "127.0.0.1",
            caller_pane_id: None,
            target_pane_id: Some(&pane.pane_id.to_string()),
            role: Some(role_str(pane.role)),
            payload_len: Some(key.len()),
            payload_blake3: Some(blake3_hex(key.as_bytes())),
            guard_rejection: None,
        })
        .await;

    Ok(Json(json!({ "ok": true })))
}

// ----- /panes/:id/paused --------------------------------------------------

#[derive(Debug, Deserialize)]
struct PausedBody {
    paused: bool,
    #[serde(default)]
    reason: Option<String>,
}

async fn pane_paused(
    State(state): State<AppState>,
    Path(id): Path<String>,
    Json(body): Json<PausedBody>,
) -> AppResult<Json<Value>> {
    let pane = resolve_pane(&state, &id)?;
    pane.paused.store(body.paused, Ordering::Relaxed);
    // Push the state change to the term so its UI updates.
    let _ = pane.try_send(ServerToTerm::Paused {
        paused: body.paused,
    });

    state
        .audit
        .write(AuditRow {
            ts: String::new(),
            kind: AuditKind::SetPaused,
            caller_addr: "127.0.0.1",
            caller_pane_id: None,
            target_pane_id: Some(&pane.pane_id.to_string()),
            role: Some(role_str(pane.role)),
            payload_len: body.reason.as_ref().map(|r| r.len()),
            payload_blake3: body.reason.as_ref().map(|r| blake3_hex(r.as_bytes())),
            guard_rejection: None,
        })
        .await;
    Ok(Json(json!({ "ok": true, "paused": body.paused })))
}

// ----- /panes/:id/visible -------------------------------------------------
//
// B5: hide/show a worker's OS window (pty + WS stay alive). Sends SetVisible to
// the term; the term is the source of truth for `PaneState.visible` and reports
// `TermToServer::Visibility` back, which updates the roster. Used by the
// controller-window sidebar's WORKERS show/hide controls.

#[derive(Debug, Deserialize)]
struct VisibleBody {
    visible: bool,
}

async fn pane_visible(
    State(state): State<AppState>,
    Path(id): Path<String>,
    Json(body): Json<VisibleBody>,
) -> AppResult<Json<Value>> {
    let pane = resolve_pane(&state, &id)?;
    if pane.role == Role::Controller {
        return Err(AppError::BadRequest("cannot hide a controller pane".into()));
    }
    pane.try_send(ServerToTerm::SetVisible {
        visible: body.visible,
    })
    .map_err(|e| AppError::Internal(anyhow::anyhow!("send: {e}")))?;
    Ok(Json(json!({ "ok": true, "visible": body.visible })))
}

// ----- /panes/:id/topic ---------------------------------------------------

#[derive(Debug, Deserialize)]
struct TopicBody {
    topic: String,
}

async fn pane_topic(
    State(state): State<AppState>,
    Path(id): Path<String>,
    Json(body): Json<TopicBody>,
) -> AppResult<Json<Value>> {
    let pane = resolve_pane(&state, &id)?;
    pane.topic.store(Arc::new(body.topic));
    Ok(Json(json!({ "ok": true })))
}

// ----- /layouts -----------------------------------------------------------
//
// Window-layout presets. These endpoints coordinate the WHOLE fleet from a
// single window's shortcut: `save` asks every connected pane for its geometry
// and writes `layouts.json`; `apply` pushes each saved geometry to the matching
// live pane. Geometry frames are display-only telemetry, so they bypass the
// send guards (a controller pane is positioned like any other).

/// How long `save` waits for panes to report their geometry before persisting
/// whatever arrived. A local round-trip to a Flutter window is a few ms; 750 ms
/// is generous headroom and keeps the endpoint snappy when a pane is wedged.
const GEOMETRY_SAVE_TIMEOUT_MS: u64 = 750;

async fn layouts_list(State(state): State<AppState>) -> Json<Value> {
    let store = state.layouts.lock().await;
    Json(json!({
        "presets": store.preset_names(),
        "active": store.active,
    }))
}

// ----- /slots -------------------------------------------------------------
//
// The slot registry (see `slots.rs`): the allocated worker dirs that define the
// fleet's capacity, independent of which workers are running. `GET` returns the
// slots with live fill-state derived from the registry; `PUT` replaces the set
// (from the launch UI's slot picker) and persists it.

/// Assemble the slot view: capacity + each slot with its live fill-state
/// (`filled`, `pane_id`, `idle_for_secs`) computed from the current worker
/// panes. `filled` uses the pure, unit-tested `slots::fill_state`; the pane
/// lookup enriches it with the bound pane's id + idle.
async fn slots_view_json(state: &AppState) -> Value {
    let store = state.slots.lock().await;
    // Only CONNECTED workers fill a slot. A disconnected/ghost worker (a dead
    // term still registered in the broker's reconnect window) must NOT keep its
    // slot "filled" — otherwise the slot vanishes from the UI: hidden from the
    // roster (it's disconnected) yet not shown as an empty "+ start" row. Treat
    // it as empty so the operator can see and restart the slot.
    let workers: Vec<_> = state
        .registry
        .list_with_role(Some(Role::Worker))
        .into_iter()
        .filter(|p| p.is_connected())
        .collect();
    let live_cwds: Vec<String> = workers.iter().map(|p| p.cwd.clone()).collect();
    let fill = crate::slots::fill_state(&store, &live_cwds);
    let slots: Vec<Value> = store
        .slots
        .iter()
        .enumerate()
        .map(|(i, s)| {
            let pane = workers
                .iter()
                .find(|p| crate::slots::normalize_cwd(&p.cwd) == s.cwd);
            json!({
                "cwd": s.cwd,
                "label": s.label,
                "filled": fill.get(i).copied().unwrap_or(false),
                "pane_id": pane.map(|p| p.pane_id.to_string()),
                "idle_for_secs": pane.map(|p| {
                    ((now_millis() - p.last_activity_at_ms.load(Ordering::Relaxed)) / 1000).max(0)
                }),
            })
        })
        .collect();
    json!({ "capacity": store.capacity(), "slots": slots })
}

async fn slots_list(State(state): State<AppState>) -> Json<Value> {
    Json(slots_view_json(&state).await)
}

#[derive(Deserialize)]
struct SlotInput {
    cwd: String,
    #[serde(default)]
    label: Option<String>,
}

#[derive(Deserialize)]
struct SlotsBody {
    #[serde(default)]
    slots: Vec<SlotInput>,
}

async fn slots_set(
    State(state): State<AppState>,
    Json(body): Json<SlotsBody>,
) -> AppResult<Json<Value>> {
    {
        let mut store = state.slots.lock().await;
        store.set(
            body.slots
                .into_iter()
                .map(|s| crate::slots::Slot {
                    cwd: s.cwd,
                    label: s.label.unwrap_or_default(),
                })
                .collect(),
        );
        store.save()?;
    }
    Ok(Json(slots_view_json(&state).await))
}

// ----- /spawn -------------------------------------------------------------
//
// Manual worker spawn from the controller sidebar (a click on a greyed empty
// slot). Shares `spawn::spawn_worker_impl` with the spawn_worker MCP tool.
// HTTP default is VISIBLE (a manual start), unlike the MCP default (hidden
// fleet).

#[derive(Deserialize)]
struct SpawnBody {
    cwd: String,
    #[serde(default)]
    label: Option<String>,
    #[serde(default)]
    hidden: Option<bool>,
}

async fn pane_spawn(
    State(state): State<AppState>,
    Json(body): Json<SpawnBody>,
) -> Json<Value> {
    match crate::spawn::spawn_worker_impl(
        &state,
        &body.cwd,
        body.label.as_deref(),
        body.hidden.unwrap_or(false),
    )
    .await
    {
        Ok(v) => Json(v),
        Err(e) => Json(json!({ "ok": false, "error": e })),
    }
}

async fn layout_save(
    State(state): State<AppState>,
    Path(name): Path<String>,
) -> AppResult<Json<Value>> {
    // Register an in-flight collector, then broadcast the query.
    let req_id = state.geometry_req_seq.fetch_add(1, Ordering::Relaxed);
    let (tx, mut rx) = tokio::sync::mpsc::unbounded_channel::<GeometryReply>();
    state.geometry_pending.insert(req_id, tx);

    let connected: Vec<Arc<PaneState>> =
        state.registry.iter().filter(|p| p.is_connected()).collect();
    let expected = connected.len();
    for pane in &connected {
        let _ = pane.try_send(ServerToTerm::QueryGeometry { req_id });
    }

    // Collect replies until every connected pane answered or the deadline hits.
    let deadline =
        tokio::time::Instant::now() + std::time::Duration::from_millis(GEOMETRY_SAVE_TIMEOUT_MS);
    let mut by_pane: std::collections::HashMap<PaneId, GeometryReply> =
        std::collections::HashMap::new();
    while by_pane.len() < expected {
        let remaining = deadline.saturating_duration_since(tokio::time::Instant::now());
        if remaining.is_zero() {
            break;
        }
        match tokio::time::timeout(remaining, rx.recv()).await {
            Ok(Some(reply)) => {
                by_pane.insert(reply.pane.pane_id, reply);
            }
            Ok(None) => break, // all senders dropped (shouldn't happen)
            Err(_) => break,   // timed out
        }
    }
    // Drop the collector so any late replies are silently ignored.
    state.geometry_pending.remove(&req_id);

    let entries: Vec<_> = by_pane.into_values().map(|r| r.into_entry()).collect();
    let saved = entries.len();

    {
        let mut store = state.layouts.lock().await;
        store.presets.insert(name.clone(), entries);
        store.active = Some(name.clone());
        store.save()?;
    }

    // Instrumentation: a save that captures fewer windows than are connected is
    // the fleet-is-partial/stale symptom — make it visible in broker.log rather
    // than needing a code audit to explain "only one window got saved".
    tracing::info!(
        preset = %name,
        queried_panes = expected,
        replied = saved,
        "layout save"
    );

    Ok(Json(json!({
        "ok": true,
        "preset": name,
        "saved": saved,
        "panes_seen": expected,
    })))
}

async fn layout_apply(
    State(state): State<AppState>,
    Path(name): Path<String>,
) -> AppResult<Json<Value>> {
    // Snapshot the preset's entries and mark it active.
    let entries = {
        let mut store = state.layouts.lock().await;
        let Some(entries) = store.presets.get(&name).cloned() else {
            return Err(AppError::PaneNotFound); // 404: no such preset
        };
        store.active = Some(name.clone());
        store.save()?;
        entries
    };

    let panes: Vec<Arc<PaneState>> = state.registry.iter().filter(|p| p.is_connected()).collect();
    let plan = plan_apply(&entries, &panes);
    let mut applied = 0;
    for (pane, entry) in &plan {
        let ok = pane
            .try_send(ServerToTerm::ApplyGeometry {
                display: entry.display.clone(),
                x_rel: entry.x_rel,
                y_rel: entry.y_rel,
                w: entry.w,
                h: entry.h,
                abs_x: entry.abs_x,
                abs_y: entry.abs_y,
            })
            .is_ok();
        if ok {
            applied += 1;
        }
    }

    // Instrumentation: `applied` < `entries` means saved windows have no live
    // pane (killed/relaunched/stale binary); `applied` < live matching panes is
    // impossible by construction. Logging both makes the partial-fleet cause of
    // "apply didn't move all windows" self-evident.
    tracing::info!(
        preset = %name,
        saved_entries = entries.len(),
        live_panes = panes.len(),
        applied,
        "layout apply"
    );

    Ok(Json(json!({
        "ok": true,
        "preset": name,
        "applied": applied,
        "entries": entries.len(),
        "panes_present": panes.len(),
    })))
}

async fn layout_delete(
    State(state): State<AppState>,
    Path(name): Path<String>,
) -> AppResult<Json<Value>> {
    let mut store = state.layouts.lock().await;
    let removed = store.presets.remove(&name).is_some();
    if store.active.as_deref() == Some(name.as_str()) {
        store.active = None;
    }
    store.save()?;
    tracing::info!(preset = %name, removed, "layout delete");
    Ok(Json(json!({ "ok": true, "removed": removed })))
}

// ----- /usage -------------------------------------------------------------
//
// Per-account Max-plan usage + failover controls. The poller (`usage.rs`) keeps
// `state.usage` fresh; these endpoints expose it (derived numbers only, never
// tokens) and let the controller trigger a manual swap / toggle auto-swap.

async fn usage_get(State(state): State<AppState>) -> Json<Value> {
    let accounts = (*state.usage.load_full()).clone();
    Json(json!({
        "autoswap": state.usage_autoswap.load(Ordering::Relaxed),
        "accounts": accounts,
    }))
}

#[derive(Debug, Deserialize)]
struct SwapBody {
    target_key: String,
}

async fn usage_swap(
    State(state): State<AppState>,
    Json(body): Json<SwapBody>,
) -> AppResult<Json<Value>> {
    crate::usage::perform_swap(&state, &body.target_key).await?;
    crate::usage::broadcast_usage_feed(&state);
    Ok(Json(json!({ "ok": true, "active": body.target_key })))
}

#[derive(Debug, Deserialize)]
struct AutoswapBody {
    enabled: bool,
}

async fn usage_autoswap(
    State(state): State<AppState>,
    Json(body): Json<AutoswapBody>,
) -> Json<Value> {
    state.usage_autoswap.store(body.enabled, Ordering::Relaxed);
    crate::usage::broadcast_usage_feed(&state);
    Json(json!({ "ok": true, "autoswap": body.enabled }))
}

// ----- helpers ------------------------------------------------------------

fn resolve_pane(state: &AppState, id: &str) -> Result<Arc<PaneState>, AppError> {
    let parsed: PaneId = id.parse().map_err(|_| AppError::PaneNotFound)?;
    state.registry.get(&parsed).ok_or(AppError::PaneNotFound)
}

fn role_str(r: Role) -> &'static str {
    match r {
        Role::Worker => "worker",
        Role::Controller => "controller",
    }
}

/// C-T: the pane summary plus, for a headless worker, its event-derived
/// `headless_state` (starting/working/idle/error) — async because it reads the
/// NDJSON ring. Used by the HTTP /panes endpoints (curl / watchdog / term).
async fn pane_summary_with_state(p: &Arc<PaneState>) -> Value {
    let mut obj = pane_summary_json(p);
    if p.headless.load(Ordering::Relaxed) {
        obj["headless_state"] = json!(crate::headless::headless_state_from_pane(p).await);
    }
    obj
}

fn pane_summary_json(p: &Arc<PaneState>) -> Value {
    let user_active_until_ms = p.user_active_until_ms.load(Ordering::Relaxed);
    let user_active = user_active_until_ms > now_millis();
    let dc_ms = p.disconnected_at_ms.load(Ordering::Relaxed);
    json!({
        "pane_id": p.pane_id.to_string(),
        "role": role_str(p.role),
        "label": p.label,
        "cwd": p.cwd,
        "cols": p.cols.load(Ordering::Relaxed),
        "rows": p.rows.load(Ordering::Relaxed),
        "ready": p.ready.load(Ordering::Relaxed),
        "paused": p.paused.load(Ordering::Relaxed),
        "visible": p.visible.load(Ordering::Relaxed),
        "headless": p.headless.load(Ordering::Relaxed),
        "user_active": user_active,
        "user_active_until_ms": if user_active_until_ms > 0 { Some(user_active_until_ms) } else { None },
        "started_at_ms": p.started_at_ms,
        "last_activity_at_ms": p.last_activity_at_ms.load(Ordering::Relaxed),
        "idle_for_secs": ((now_millis() - p.last_activity_at_ms.load(Ordering::Relaxed)) / 1000).max(0),
        "disconnected_at_ms": if dc_ms > 0 { Some(dc_ms) } else { None },
        "connected": p.is_connected(),
        "bus_subscribed": p.is_connected(),
        "last_bus_ack_id": p.last_bus_ack_id.load(Ordering::Relaxed),
        "dropped_output_frames": p.dropped_output_frames.load(Ordering::Relaxed),
    })
}

// `(StatusCode, Json)` is the canonical error response shape from axum.
#[allow(dead_code)]
fn problem(status: StatusCode, body: Value) -> impl IntoResponse {
    (status, Json(body))
}
