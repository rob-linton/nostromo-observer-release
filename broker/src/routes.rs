//! HTTP routes.

use crate::audit::{blake3_hex, AuditKind, AuditRow};
use crate::auth::bearer_and_host;
use crate::error::{AppError, AppResult};
use crate::layout::{plan_apply, GeometryReply};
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
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::sync::atomic::Ordering;
use std::sync::Arc;

pub fn build_router(state: AppState) -> Router {
    // MCP service is a tower::Service. Wrap in same bearer + Host middleware
    // via the authed router below.
    let mcp_state = state.clone();

    // Idle sessions are reaped from memory after an hour, and a reaped session
    // is restored on its next request instead of answering 404 (which made
    // Claude Code drop term-broker after a quiet hour): see `mcp_session`.
    let mcp_service =
        crate::mcp_session::build_mcp_service(mcp_state, crate::mcp_session::MCP_SESSION_IDLE);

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
        .route("/panes/:id/console-lease", post(pane_console_lease))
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
        .route("/usage/import-long-lived", post(usage_import_long_lived))
        .route("/usage/capped", post(usage_capped))
        .route("/usage/reading", post(usage_reading))
        .route("/usage/checkpoint", post(usage_checkpoint))
        .route(
            "/usage/nopoll",
            get(usage_nopoll_get).post(usage_nopoll_add),
        )
        .route("/usage/nopoll/:account", delete(usage_nopoll_remove))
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
///
/// **OP-15.** `questions: []` is ambiguous on its own — it means "nothing changed
/// since your cursor", which looks identical whether nothing is pending or three
/// questions are. That conflation is what let a pending question read as "0" on the
/// console. So EVERY response also carries the ABSOLUTE state, independent of the
/// caller's cursor: `open` / `open_ids` (what is pending right now),
/// `oldest_open_asked_at` (how long it has been waiting) and `served_at` (when the
/// broker produced this answer). A consumer can then render "N pending" from any
/// response, and — because `served_at` only advances on a reply it actually
/// received — can tell a genuine 0 from "I could not reach the ship", which is the
/// distinction the incident turned on.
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
    let open_ids = store.open_ids();
    Json(json!({
        "ok": true,
        "questions": items,
        "seq": store.seq,
        // Absolute, cursor-independent truth (OP-15) — never omit these.
        "open": open_ids.len(),
        "open_ids": open_ids,
        "oldest_open_asked_at": store.oldest_open_asked_at(),
        "served_at": now_millis(),
    }))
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
    // §9.8 PART 2: stamp the console-path liveness. The bridge re-announces every ~30 s
    // (bridge/src/fanout.rs `% 30`) — one fleet-tick — so this is the broker's periodic
    // check-in from the console's path to this ship. bridge_token-gated (require_token above),
    // so no local term/controller traffic can freshen it. The Fleet-Inbox loop reads it to
    // warn the operator when the console path goes dark (see inbox::console_unseen_note).
    state
        .console_last_seen_ms
        .store(now_millis(), std::sync::atomic::Ordering::Relaxed);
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
            guard_rejection: None, submitted: None,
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

    /// The HTTP roster must carry the pane's `topic`.
    ///
    /// It was stored (`PaneState::topic`, set by `set_pane_topic`, which `/tick` pushes
    /// every cycle) and it was surfaced to the TERM sidebar's roster
    /// (`bus.rs::PaneRosterSnapshot`) — and the field's own doc comment in `registry.rs`
    /// says "surfaced in the roster". But `pane_summary_json`, the roster the bridge and
    /// the Flag Bridge console read, never emitted it. The console consequently rendered
    /// every crew chip as a bare role word where the design shows what the pane is doing.
    /// A doc comment that describes a behaviour the code does not have is exactly the kind
    /// of claim only a test can hold honest.
    /// The HTTP roster must carry the pane's `model`.
    ///
    /// The Flag Bridge crew chips rendered `DOCS-DEPLOY · Crew · ?` against a design
    /// showing `CREW-1 · wiring the console UI · [Opus 4.8]`. The `?` was not a plumbing
    /// failure — the bridge maps `model` and the console's `PaneSummary` carries it —
    /// the broker simply never emitted one. `"model"` appeared in ZERO places across
    /// every clone on the box.
    #[tokio::test]
    async fn the_http_roster_carries_a_pty_panes_model_from_its_own_status_line() {
        let state = crate::state::AppState::for_test();
        let pane = crate::registry::PaneState::new(
            crate::registry::Role::Controller,
            "ctrl".into(),
            "/tmp".into(),
            80,
            24,
            "tok".into(),
        );
        state.registry.insert(pane.clone());

        // No screen yet: absent, not empty. A blank badge reads as "no model"; the
        // viewer's "?" reads as "not reported", which is the true state.
        assert!(
            pane_summary_with_state(&pane).await["model"].is_null(),
            "an unread screen must leave the model absent"
        );

        *pane.screen_text.lock().await =
            "  ⏵⏵ bypass permissions on · Opus 4.8 · 42% context left\n".to_string();
        assert_eq!(
            pane_summary_with_state(&pane).await["model"],
            "Opus 4.8",
            "a pty pane's model comes from its OWN status line — the scanner the model \
             relay already uses for the controller works for any pty pane"
        );
    }

    #[tokio::test]
    async fn the_http_roster_carries_the_pane_topic() {
        let state = crate::state::AppState::for_test();
        let pane = crate::registry::PaneState::new(
            crate::registry::Role::Worker,
            "w1".into(),
            "/tmp".into(),
            80,
            24,
            "tok".into(),
        );
        state.registry.insert(pane.clone());

        // Unset: the key must be null, NOT an empty string. An empty topic would render
        // as a blank chip, which reads as "doing nothing" rather than "not reported".
        let before = pane_summary_json(&pane);
        assert!(
            before["topic"].is_null(),
            "an unset topic must be null, not \"\": {}",
            before["topic"]
        );

        pane.topic
            .store(std::sync::Arc::new("wiring the console UI".to_string()));
        let after = pane_summary_json(&pane);
        assert_eq!(
            after["topic"], "wiring the console UI",
            "set_pane_topic must reach the roster the console reads"
        );
    }

    // Building the full router must not panic on a route conflict (the
    // static `/pairing/clients/active` vs param `/pairing/clients/:id`).
    #[tokio::test]
    async fn router_builds_without_route_conflict() {
        let _ = build_router(crate::state::AppState::for_test());
    }

    /// OP-15: `GET /questions` must let a poller tell "nothing is pending" from
    /// "I could not see you". The delta list alone cannot — a caught-up consumer
    /// gets `questions: []` whether the store is empty or full — so every response
    /// carries the ABSOLUTE `open` / `open_ids` / `oldest_open_asked_at` plus a
    /// `served_at` stamp. Without those fields this test fails on the first
    /// caught-up poll, which is exactly the state the console was in.
    #[tokio::test]
    async fn questions_response_carries_absolute_pending_state_and_freshness() {
        let state = crate::state::AppState::for_test();
        let get = |since: u64| {
            let s = state.clone();
            async move {
                questions_since(State(s), Query(QuestionsSinceQuery { since })).await.0
            }
        };

        // (a) genuinely empty store.
        let empty = get(0).await;
        assert_eq!(empty["open"], 0, "empty store reports 0 pending");
        assert_eq!(empty["open_ids"].as_array().map(Vec::len), Some(0));
        assert!(
            empty["oldest_open_asked_at"].is_null(),
            "nothing open → no oldest"
        );
        let t0 = empty["served_at"].as_i64().expect("served_at is a number");
        assert!(t0 > 0, "served_at is a real wall-clock stamp");

        // Two pending questions.
        {
            let mut store = state.questions.lock().await;
            store
                .ask(
                    "iid", "TESTSHIP", "first pending question",
                    crate::questions::Severity::High, "", vec![], 1_000,
                )
                .expect("ask 1");
            store
                .ask(
                    "iid", "TESTSHIP", "second pending question",
                    crate::questions::Severity::Routine, "", vec![], 2_000,
                )
                .expect("ask 2");
        }

        // (b) a consumer that is CAUGHT UP gets an empty delta — and must still be
        // told two questions are pending. This is the incident, in one assertion.
        let seq = get(0).await["seq"].as_u64().expect("seq");
        let caught_up = get(seq).await;
        assert_eq!(
            caught_up["questions"].as_array().map(Vec::len),
            Some(0),
            "caught up → no deltas"
        );
        assert_eq!(
            caught_up["open"], 2,
            "an empty delta must NOT read as 'nothing pending'"
        );
        let ids: Vec<String> = caught_up["open_ids"]
            .as_array()
            .unwrap()
            .iter()
            .map(|v| v.as_str().unwrap().to_string())
            .collect();
        assert_eq!(ids, vec!["TESTSHIP-q1", "TESTSHIP-q2"], "which ones are pending");
        assert_eq!(
            caught_up["oldest_open_asked_at"], 1_000,
            "age of the oldest pending question, so a consumer can escalate"
        );
        assert!(
            caught_up["served_at"].as_i64().unwrap() >= t0,
            "served_at advances only on a response the caller actually received"
        );

        // (c) answering one leaves one pending — the absolute count tracks status,
        // not merely existence.
        {
            let mut store = state.questions.lock().await;
            store
                .answer("TESTSHIP-q1", "go ahead", None, "console:test", 3_000)
                .expect("answer");
        }
        let after = get(seq).await;
        assert_eq!(after["open"], 1, "answered question is no longer pending");
        assert_eq!(
            after["oldest_open_asked_at"], 2_000,
            "oldest-open moves to the remaining question"
        );
        assert_eq!(
            after["questions"].as_array().map(Vec::len),
            Some(1),
            "the answer is still delivered as a delta"
        );
    }

    // H7 (S4.3): the double-C-c guard keys off this; it must catch every wire
    // spelling of Ctrl-C and nothing else.
    #[test]
    fn is_ctrl_c_matches_every_spelling_only() {
        let mut checked = 0;
        for k in ["C-c", "c-c", "  C-C ", "ctrl-c", "Ctrl+C", "^c"] {
            assert!(is_ctrl_c(k), "{k:?} must be recognised as Ctrl-C");
            checked += 1;
        }
        for k in ["C-d", "esc", "enter", "c", "cc", ""] {
            assert!(!is_ctrl_c(k), "{k:?} must NOT be Ctrl-C");
            checked += 1;
        }
        assert_eq!(checked, 12, "non-vacuity: every case exercised");
    }

    // H7 (S4.3): only a HUMAN console origin drives the lease/attribution; an
    // agent/system origin (or none) takes no lease and keeps the loopback addr.
    #[test]
    fn origin_console_client_and_audit_addr() {
        let human = Some(Origin {
            kind: OriginKind::Human,
            client_id: Some("nkc-7".into()),
            label: Some("review-phone".into()),
            ip: None,
        });
        assert_eq!(human.as_ref().unwrap().console_client(), Some("nkc-7"));
        assert_eq!(origin_caller_addr(&human), "console:nkc-7");

        // Agent origin: no lease, loopback addr (the orchestrator's own path).
        let agent = Some(Origin {
            kind: OriginKind::Agent,
            client_id: Some("nkc-7".into()),
            label: None,
            ip: None,
        });
        assert_eq!(agent.as_ref().unwrap().console_client(), None);
        assert_eq!(origin_caller_addr(&agent), "127.0.0.1");
        assert_eq!(origin_caller_addr(&None), "127.0.0.1");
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
            guard_rejection: None, submitted: None,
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
            guard_rejection: None, submitted: None,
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
    // `?role=` keys on the frozen wire values; `all` (and anything unknown) yields
    // no filter, which the branch below turns into "list everything".
    let filter = q.role.as_deref().and_then(Role::from_wire);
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

/// H7 (S4.3): the provenance of an input/control send. The BRIDGE stamps this
/// server-side from the authenticated console peer (H9, w2) — a client can't
/// forge it because the `/input`+`/control` routes require the broker bearer and
/// the bridge deserialises into typed bodies. A `human` origin with a
/// `client_id` takes the 60 s driver lease + opens the 5 min no-auto-Enter
/// window; `agent`/`system` origins take no lease.
#[derive(Debug, Clone, Deserialize)]
#[serde(rename_all = "lowercase")]
enum OriginKind {
    Human,
    Agent,
    System,
}

impl Default for OriginKind {
    fn default() -> Self {
        OriginKind::Agent
    }
}

#[derive(Debug, Clone, Deserialize)]
struct Origin {
    #[serde(default)]
    kind: OriginKind,
    #[serde(default)]
    client_id: Option<String>,
    #[serde(default)]
    label: Option<String>,
    #[serde(default)]
    #[allow(dead_code)] // recorded for future ip-scoped attribution; not read yet
    ip: Option<String>,
}

impl Origin {
    /// The console `client_id` iff this is a human console origin — the value
    /// that drives the driver lease + the console-active guard. `agent`/`system`
    /// origins return `None` (they take no lease).
    fn console_client(&self) -> Option<&str> {
        match self.kind {
            OriginKind::Human => self.client_id.as_deref(),
            _ => None,
        }
    }
}

/// The `caller_addr` recorded in the audit for a console-origin write — carries
/// `origin.client_id` (DoD: "audit rows carry origin.client_id"). Non-console
/// writes keep the loopback address.
fn origin_caller_addr(origin: &Option<Origin>) -> String {
    match origin.as_ref().and_then(Origin::console_client) {
        Some(cid) => format!("console:{cid}"),
        None => "127.0.0.1".to_string(),
    }
}

/// The NOSTROMO-LINK traffic-log `from` label for a send. A console-origin write
/// reads `console:<label|client_id>` (DoD); otherwise fall back to the active
/// controller's label (unchanged behaviour).
fn origin_feed_from(state: &AppState, origin: &Option<Origin>) -> String {
    if let Some(o) = origin.as_ref() {
        if let Some(cid) = o.console_client() {
            return format!("console:{}", o.label.as_deref().unwrap_or(cid));
        }
    }
    state
        .registry
        .active_controller()
        .map(|c| c.label.clone())
        .unwrap_or_else(|| "controller".into())
}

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
    /// H7 (S4.3): the send's provenance (bridge-stamped for a console write).
    #[serde(default)]
    origin: Option<Origin>,
    /// H7 (S4.3): the broker sends the separated Enter itself (300 ms after the
    /// text, guard-re-checked) rather than gluing a CR the term must split — so a
    /// text-then-Enter pair can't be split by a dropped hop. Overrides
    /// `press_enter` (they would otherwise double-submit). Audited as `submitted`.
    #[serde(default)]
    submit: bool,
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
    // H7: a human console origin carries the lease-holder id; the guard lets the
    // holder renew but refuses another console / the MCP controller.
    let caller_console = body
        .origin
        .as_ref()
        .and_then(Origin::console_client)
        .map(str::to_string);
    let caller_addr = origin_caller_addr(&body.origin);

    if let Err(g) = check_send_guards(
        &state.registry,
        &pane,
        None,
        body.allow_controller,
        caller_console.as_deref(),
    ) {
        state
            .audit
            .write(AuditRow {
                ts: String::new(),
                kind: AuditKind::GuardRejection,
                caller_addr: &caller_addr,
                caller_pane_id: None,
                target_pane_id: Some(&pane.pane_id.to_string()),
                role: Some(role_str(pane.role)),
                payload_len: Some(body.text.len()),
                payload_blake3: Some(blake3_hex(body.text.as_bytes())),
                guard_rejection: Some(&g.to_string()),
                submitted: None,
            })
            .await;
        return Err(AppError::Guard(g));
    }

    let payload = body.text.clone();
    let payload_hash = blake3_hex(payload.as_bytes());
    let payload_len = payload.len();
    let feed_text = body.text.clone();
    let target_label = pane.label.clone();
    // With `submit:true` the broker owns the Enter, so the text must NOT carry a
    // glued CR (that would double-submit).
    let press_enter = if body.submit { false } else { body.press_enter };

    pane.try_send(ServerToTerm::Input {
        text: body.text,
        press_enter,
    })
    .map_err(|_| AppError::PaneGone)?;

    pane.bump_activity();

    // H7: a human console write takes/renews the 60 s driver lease and opens the
    // 5 min no-auto-Enter window on this pane.
    if let Some(cid) = caller_console.as_deref() {
        pane.mark_console_active(cid);
        pane.mark_human_keystroke();
    }

    // H7: `submit:true` — the broker sends the separated Enter itself, audited on
    // this same row as `submitted`. The holder id lets the flush's guard re-check
    // recognise the console as the lease holder rather than refuse itself.
    let submitted = if body.submit {
        crate::bus::schedule_submit_enter(
            &state,
            &pane,
            caller_console.clone(),
            body.allow_controller,
        );
        Some(true)
    } else {
        None
    };

    state
        .audit
        .write(AuditRow {
            ts: String::new(),
            kind: AuditKind::SendInput,
            caller_addr: &caller_addr,
            caller_pane_id: None,
            target_pane_id: Some(&pane.pane_id.to_string()),
            role: Some(role_str(pane.role)),
            payload_len: Some(payload_len),
            payload_blake3: Some(payload_hash),
            guard_rejection: None,
            submitted,
        })
        .await;

    // Surface the nudge in the NOSTROMO-LINK traffic log (parity with MCP
    // send_input); a console write reads `console:<label>` (H7).
    let from = origin_feed_from(&state, &body.origin);
    crate::bus::record_injection(&state, from, "nudge".into(), feed_text, target_label).await;

    Ok(Json(json!({ "ok": true, "bytes_written": payload_len, "submitted": submitted })))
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
    /// H7 (S4.3): the send's provenance (bridge-stamped for a console write).
    #[serde(default)]
    origin: Option<Origin>,
    /// H7 (S4.3): acknowledge that a second `C-c` within 5 s would EXIT Claude
    /// Code; required to send it (otherwise refused `double-ctrl-c`).
    #[serde(default)]
    confirm_exit: bool,
}

/// H7 (S4.3): does this control key resolve to Ctrl-C? (the sequence that, sent
/// twice at an idle prompt, exits Claude Code). Case/format tolerant.
pub(crate) fn is_ctrl_c(key: &str) -> bool {
    matches!(
        key.trim().to_ascii_lowercase().as_str(),
        "c-c" | "ctrl-c" | "ctrl+c" | "^c"
    )
}

async fn pane_control(
    State(state): State<AppState>,
    Path(id): Path<String>,
    Json(body): Json<ControlBody>,
) -> AppResult<Json<Value>> {
    let pane = resolve_pane(&state, &id)?;
    let caller_console = body
        .origin
        .as_ref()
        .and_then(Origin::console_client)
        .map(str::to_string);
    let caller_addr = origin_caller_addr(&body.origin);

    if let Err(g) = check_send_guards(
        &state.registry,
        &pane,
        None,
        body.allow_controller,
        caller_console.as_deref(),
    ) {
        state
            .audit
            .write(AuditRow {
                ts: String::new(),
                kind: AuditKind::GuardRejection,
                caller_addr: &caller_addr,
                caller_pane_id: None,
                target_pane_id: Some(&pane.pane_id.to_string()),
                role: Some(role_str(pane.role)),
                payload_len: None,
                payload_blake3: None,
                guard_rejection: Some(&g.to_string()),
                submitted: None,
            })
            .await;
        return Err(AppError::Guard(g));
    }

    // H7: refuse a SECOND C-c within 5 s unless the caller confirms the exit.
    let cc = is_ctrl_c(&body.key);
    if cc && pane.is_recent_ctrl_c() && !body.confirm_exit {
        let g = crate::error::GuardRejection::DoubleCtrlC;
        state
            .audit
            .write(AuditRow {
                ts: String::new(),
                kind: AuditKind::GuardRejection,
                caller_addr: &caller_addr,
                caller_pane_id: None,
                target_pane_id: Some(&pane.pane_id.to_string()),
                role: Some(role_str(pane.role)),
                payload_len: None,
                payload_blake3: None,
                guard_rejection: Some(&g.to_string()),
                submitted: None,
            })
            .await;
        return Err(AppError::Guard(g));
    }

    let key = body.key.clone();
    // Headless interrupt keys become the stdin control request, never the
    // term's SIGINT (which kills `claude -p`); see headless::control_message.
    let request_id =
        crate::headless::send_control_key(&pane, body.key).map_err(|_| AppError::PaneGone)?;
    pane.bump_activity();
    if cc {
        pane.mark_ctrl_c();
    }
    // A human console control key renews the lease + human-keystroke window.
    if let Some(cid) = caller_console.as_deref() {
        pane.mark_console_active(cid);
        pane.mark_human_keystroke();
    }

    state
        .audit
        .write(AuditRow {
            ts: String::new(),
            kind: AuditKind::SendControl,
            caller_addr: &caller_addr,
            caller_pane_id: None,
            target_pane_id: Some(&pane.pane_id.to_string()),
            role: Some(role_str(pane.role)),
            payload_len: Some(key.len()),
            payload_blake3: Some(blake3_hex(key.as_bytes())),
            guard_rejection: None,
            submitted: None,
        })
        .await;

    Ok(Json(match request_id {
        Some(rid) => json!({ "ok": true, "interrupt": "control_request", "request_id": rid }),
        None => json!({ "ok": true }),
    }))
}

// ----- /panes/:id/console-lease (H7/S4.3)---------------------------------

#[derive(Debug, Deserialize)]
struct ConsoleLeaseBody {
    client_id: String,
    /// `heartbeat` renews the 60 s lease (an armed-but-idle console that isn't
    /// typing keystrokes); `release` drops it (disarm / target switch / socket
    /// close). Only the current holder may renew or release.
    action: String,
}

/// `POST /panes/:id/console-lease` — the bridge→broker seam that lets a console
/// hold its driver lease while armed-idle (heartbeat) and drop it immediately on
/// disarm/switch/close (release), without waiting for the 60 s lapse. The
/// per-keystroke renewal in `pane_input`/`pane_control` covers active typing;
/// this covers the armed-idle and explicit-release cases. Guard-free by design
/// (it only moves a pane's OWN lease and is bearer-authed like every route).
async fn pane_console_lease(
    State(state): State<AppState>,
    Path(id): Path<String>,
    Json(body): Json<ConsoleLeaseBody>,
) -> AppResult<Json<Value>> {
    let pane = resolve_pane(&state, &id)?;
    match body.action.as_str() {
        "heartbeat" | "arm" => {
            // Renew only if free or already held by this client — never steal a
            // live lease from another console.
            match pane.console_lease() {
                Some((_, holder)) if holder != body.client_id => {
                    return Ok(Json(json!({
                        "ok": false, "error": "console-active", "held_by": holder
                    })));
                }
                _ => {
                    pane.mark_console_active(&body.client_id);
                    let (until, _) = pane.console_lease().unwrap_or((0, String::new()));
                    Ok(Json(json!({ "ok": true, "console_active_until_ms": until })))
                }
            }
        }
        "release" => {
            let released = pane.release_console_lease(&body.client_id);
            Ok(Json(json!({ "ok": true, "released": released })))
        }
        other => Ok(Json(json!({ "ok": false, "error": format!("unknown action: {other}") }))),
    }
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
            guard_rejection: None, submitted: None,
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
// Default HIDDEN, same as the MCP tool (operator 2026-09-23: every worker
// starts hidden — a visible window costs render CPU; reveal it from the XO
// sidebar's ◉/∅ toggle or set_worker_visible). The XO is never spawned here.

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
        body.hidden.unwrap_or(true),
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
    // The anti-thrash cooldown, made visible. It used to gate silently — the poller found a
    // target, hit the window, and `return`ed with no log and nothing in the API, so an
    // operator watching a capped account had no way to tell "no swap is warranted" from
    // "a swap is warranted but suppressed for another 11 minutes". Now it is persisted
    // across restarts too, so it can be in force on a broker that has only just started,
    // which makes it that much less guessable.
    let last_swap_ms = state.usage_last_swap_ms.load(Ordering::Relaxed);
    let cooldown_secs = state.usage_config.swap_cooldown_secs;
    let remaining = crate::usage::cooldown_remaining_ms(
        last_swap_ms,
        crate::time_util::now_millis(),
        cooldown_secs,
    );
    Json(json!({
        "autoswap": state.usage_autoswap.load(Ordering::Relaxed),
        "accounts": accounts,
        "last_swap_ms": last_swap_ms,
        "swap_cooldown_secs": cooldown_secs,
        "cooldown_active": remaining > 0,
        "cooldown_remaining_ms": remaining,
        // The last or running account-switch sequence (checkpoint, swap, resume); no secrets.
        "switch": crate::account_switch::status(&state),
    }))
}

#[derive(Debug, Deserialize)]
struct SwapBody {
    target_key: String,
    /// A PLANNED switch by hand (operator, 23 Dec 2026): the lanes update their checkpoints
    /// first (up to `checkpoint_timeout_secs`), then the sign-in file is written, then the lanes
    /// are told to resume. Runs in the background; GET /usage `switch` shows its progress.
    /// Default false: the swap happens now (callers that need it done on return: the outside
    /// guard, sync-claude-accounts), and the lanes are still told to resume afterwards.
    #[serde(default)]
    planned: bool,
}

async fn usage_swap(
    State(state): State<AppState>,
    Json(body): Json<SwapBody>,
) -> AppResult<Json<Value>> {
    if body.planned {
        if crate::account_switch::in_progress(&state) {
            return Ok(Json(
                json!({ "ok": false, "error": "an account switch is already in progress" }),
            ));
        }
        crate::account_switch::spawn_switch(
            &state,
            body.target_key.clone(),
            true,
            "a switch by hand".into(),
        );
        return Ok(Json(json!({
            "ok": true,
            "active": body.target_key,
            "planned": true,
            "pending": true,
            "checkpoint_timeout_secs": state.usage_config.checkpoint_timeout_secs,
        })));
    }
    let st =
        crate::account_switch::switch(&state, &body.target_key, false, "a switch by hand").await?;
    crate::usage::broadcast_usage_feed(&state);
    Ok(Json(
        json!({ "ok": true, "active": body.target_key, "switch": st }),
    ))
}

#[derive(Debug, Deserialize)]
struct AutoswapBody {
    enabled: bool,
}

async fn usage_autoswap(
    State(state): State<AppState>,
    Json(body): Json<AutoswapBody>,
) -> Json<Value> {
    // Set + persist via the shared helper, so this route and the term's ACCOUNTS
    // panel (a `SetAutoSwap` WS frame) cannot drift apart again — they did, and the
    // panel was the unpersisted half.
    let (persisted, persist_error) = crate::usage::apply_autoswap(&state, body.enabled);
    crate::usage::broadcast_usage_feed(&state);
    Json(json!({
        "ok": true,
        "autoswap": body.enabled,
        "persisted": persisted,
        "persist_error": persist_error,
    }))
}

// ----- /usage/import-long-lived -------------------------------------------
//
// Files an account's long-lived (one-year, inference-only) token in the vault (operator, 23 Dec
// 2026; bin/nostromo-long-lived-load.py is the caller). The token travels in the request body
// ONLY. The body is parsed here from raw bytes, never through axum's `Json` extractor, whose
// rejection text can quote the body; no error, log line or response carries the token.

fn import_err(code: StatusCode, msg: &str) -> (StatusCode, Json<Value>) {
    (code, Json(json!({ "ok": false, "error": msg })))
}

async fn usage_import_long_lived(
    State(state): State<AppState>,
    body: axum::body::Bytes,
) -> (StatusCode, Json<Value>) {
    let Ok(v) = serde_json::from_slice::<Value>(&body) else {
        return import_err(StatusCode::BAD_REQUEST, "body is not a JSON object");
    };
    let account = v.get("account").and_then(Value::as_str).unwrap_or("");
    let token = v.get("access_token").and_then(Value::as_str).unwrap_or("");
    let Some(minted_ms) = v.get("minted_ms").and_then(Value::as_i64) else {
        return import_err(StatusCode::BAD_REQUEST, "minted_ms (epoch ms) is required");
    };
    let expires_ms = v.get("expires_ms").and_then(Value::as_i64);
    if account.trim().is_empty() {
        return import_err(
            StatusCode::BAD_REQUEST,
            "account (an email in the usage vault) is required",
        );
    }
    match crate::usage::import_long_lived(&state, account, token, minted_ms, expires_ms).await {
        Ok(o) => {
            crate::usage::broadcast_usage_feed(&state);
            (StatusCode::OK, Json(json!({ "ok": true, "imported": o })))
        }
        Err(crate::usage::ImportRefused::UnknownAccount(a)) => {
            // The account name is the caller's own label text, never the token.
            let a: String = a.chars().take(120).collect();
            import_err(
                StatusCode::NOT_FOUND,
                &format!("unknown account {a:?}: not an email or account_key in the usage vault"),
            )
        }
        Err(crate::usage::ImportRefused::BadToken) => {
            import_err(StatusCode::BAD_REQUEST, "access_token is missing or malformed")
        }
        Err(crate::usage::ImportRefused::BadDates) => import_err(
            StatusCode::BAD_REQUEST,
            "minted_ms/expires_ms are not plausible (mint after 2025, not in the future; expiry after mint)",
        ),
    }
}

// ----- /usage/capped ------------------------------------------------------
//
// The cap-driven switch (operator, 23 Dec 2026): the outside guard saw the XO stop on a
// rate_limit error while the active account's usage cannot be read. Marks it capped until reset
// and swaps to the next target (`usage::mark_active_capped`).

#[derive(Debug, Deserialize, Default)]
struct CappedBody {
    #[serde(default)]
    resets_at_ms: Option<i64>,
}

async fn usage_capped(
    State(state): State<AppState>,
    body: Option<Json<CappedBody>>,
) -> (StatusCode, Json<Value>) {
    let resets = body.and_then(|Json(b)| b.resets_at_ms);
    match crate::usage::mark_active_capped(&state, resets).await {
        Ok(o) => (
            StatusCode::OK,
            Json(json!({ "ok": o.error.is_none(), "capped": o })),
        ),
        Err(e) => (
            StatusCode::CONFLICT,
            Json(json!({ "ok": false, "error": e.to_string() })),
        ),
    }
}

// ----- /usage/reading -----------------------------------------------------
//
// A weekly reading for a named account, taken from a turn on that account's own long-lived token
// (operator, 28 Dec 2026; bin/nostromo-batch-prime.py is the caller). Numbers and the account's
// name only: no token is in the body, and none is in the answer.

#[derive(Debug, Deserialize)]
struct ReadingBody {
    account: String,
    seven_day_pct: f64,
    #[serde(default)]
    resets_at_ms: Option<i64>,
    #[serde(default)]
    status: String,
}

async fn usage_reading(
    State(state): State<AppState>,
    body: axum::body::Bytes,
) -> (StatusCode, Json<Value>) {
    let Ok(b) = serde_json::from_slice::<ReadingBody>(&body) else {
        return import_err(
            StatusCode::BAD_REQUEST,
            "body must be {account, seven_day_pct, resets_at_ms?, status?}",
        );
    };
    match crate::usage::store_account_reading(
        &state,
        &b.account,
        b.seven_day_pct,
        b.resets_at_ms,
        &b.status,
    )
    .await
    {
        Ok(o) => (StatusCode::OK, Json(json!({ "ok": true, "stored": o }))),
        Err(crate::usage::ReadingRefused::UnknownAccount(a)) => import_err(
            StatusCode::NOT_FOUND,
            &format!("unknown account {a:?}: not an email or account_key in the usage vault"),
        ),
        Err(crate::usage::ReadingRefused::BadNumbers) => import_err(
            StatusCode::BAD_REQUEST,
            "seven_day_pct must be a percent (0..1000) and resets_at_ms ahead, within eight days",
        ),
    }
}

// ----- /usage/checkpoint --------------------------------------------------
//
// Lane checkpoints outside an account switch (operator, 23 Dec 2026; account_switch.rs):
// `{"action":"request"}` asks lanes to update their checkpoint now (the tick's scheduled
// request); `{"action":"resume"}` gives a lane the read-verify-continue instruction (a remote
// lane restarted with --continue on the new account). `panes`: pane ids or labels; omitted =
// every worker.

#[derive(Debug, Deserialize)]
struct CheckpointBody {
    action: String,
    #[serde(default)]
    panes: Option<Vec<String>>,
}

async fn usage_checkpoint(
    State(state): State<AppState>,
    Json(body): Json<CheckpointBody>,
) -> (StatusCode, Json<Value>) {
    let only: Option<Vec<PaneId>> = body.panes.as_ref().map(|names| {
        state
            .registry
            .iter()
            .filter(|p| {
                names
                    .iter()
                    .any(|n| *n == p.label || *n == p.pane_id.to_string())
            })
            .map(|p| p.pane_id)
            .collect()
    });
    match body.action.as_str() {
        "request" => {
            let asks =
                crate::account_switch::ask_checkpoints(&state, "requested", only.as_deref()).await;
            let told: Vec<_> = asks
                .iter()
                .filter(|a| a.sent)
                .map(|a| a.label.clone())
                .collect();
            let missed: Vec<_> = asks
                .iter()
                .filter(|a| !a.sent)
                .map(|a| a.label.clone())
                .collect();
            (
                StatusCode::OK,
                Json(json!({ "ok": true, "asked": told, "not_reached": missed })),
            )
        }
        "resume" => {
            let told = crate::account_switch::tell_resume(&state, only.as_deref()).await;
            (StatusCode::OK, Json(json!({ "ok": true, "told": told })))
        }
        _ => (
            StatusCode::BAD_REQUEST,
            Json(json!({ "ok": false, "error": "action must be request or resume" })),
        ),
    }
}

// ----- /usage/nopoll ------------------------------------------------------
//
// The operator's per-account no-poll list (`~/.nostromo-review-term/usage-nopoll.json`, operator
// 10 Dec 2026): back one account off the usage poller without stopping it for all. The
// poller re-reads the file every cycle, so these take effect on the next cycle, no restart.

type NoPollResult = Result<Json<Value>, (StatusCode, Json<Value>)>;

fn nopoll_err(code: StatusCode, msg: impl Into<String>) -> (StatusCode, Json<Value>) {
    (code, Json(json!({ "ok": false, "error": msg.into() })))
}

fn nopoll_path() -> Result<std::path::PathBuf, (StatusCode, Json<Value>)> {
    crate::usage::NoPollList::path()
        .map_err(|e| nopoll_err(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))
}

/// The list as JSON, each entry with its expiry state and the account it names (if known).
async fn nopoll_view(
    state: &AppState,
    list: &crate::usage::NoPollList,
    path: &std::path::Path,
    error: Option<String>,
) -> Value {
    let now = now_millis();
    let mut rows = Vec::new();
    for (name, e) in &list.accounts {
        let known = crate::usage::resolve_known_account(state, name).await;
        rows.push(json!({
            "account": name,
            "account_key": known.as_ref().map(|k| k.0.clone()),
            "known": known.is_some(),
            "until_ms": e.until_ms,
            "in_force": e.in_force(now),
            "expired": !e.in_force(now),
            "remaining_ms": e.until_ms.map(|u| (u - now).max(0)),
            "reason": e.reason,
            "added_at_ms": e.added_at_ms,
            "added_by": e.added_by,
        }));
    }
    json!({
        "ok": error.is_none(),
        "path": path.display().to_string(),
        "now_ms": now,
        "accounts": rows,
        // A non-null error means the file is unreadable or unparsable: the poller is then
        // treating the list as EMPTY (polling everyone) until it is fixed or deleted.
        "error": error,
    })
}

async fn usage_nopoll_get(State(state): State<AppState>) -> NoPollResult {
    let path = nopoll_path()?;
    let (list, error) = match crate::usage::NoPollList::load_at(&path) {
        Ok(l) => (l, None),
        Err(e) => (crate::usage::NoPollList::default(), Some(e)),
    };
    Ok(Json(nopoll_view(&state, &list, &path, error).await))
}

#[derive(Debug, Deserialize)]
struct NoPollAddBody {
    account: String,
    #[serde(default)]
    minutes: Option<f64>,
    #[serde(default)]
    reason: Option<String>,
    #[serde(default)]
    by: Option<String>,
}

async fn usage_nopoll_add(
    State(state): State<AppState>,
    Json(body): Json<NoPollAddBody>,
) -> NoPollResult {
    let Some((key, email)) = crate::usage::resolve_known_account(&state, &body.account).await
    else {
        return Err(nopoll_err(
            StatusCode::NOT_FOUND,
            format!(
                "unknown account {:?}: not an email or account_key in the usage vault",
                body.account
            ),
        ));
    };
    let now = now_millis();
    let until_ms = match body.minutes {
        None => None,
        Some(m) if m.is_finite() && m > 0.0 => {
            Some(now.saturating_add((m * 60_000.0).min(i64::MAX as f64) as i64))
        }
        Some(m) => {
            return Err(nopoll_err(
                StatusCode::BAD_REQUEST,
                format!("minutes must be a positive number (got {m}); omit it for until removed"),
            ))
        }
    };
    let entry = crate::usage::NoPollEntry {
        until_ms,
        reason: body.reason.unwrap_or_default(),
        added_at_ms: now,
        added_by: body.by.unwrap_or_else(|| "http".into()),
    };
    // Listed under the email when the account has one (readable), else its key. The poller
    // matches either, so a name given as the key is the same account.
    let name = email.clone().unwrap_or_else(|| key.clone());
    let path = nopoll_path()?;
    // Drop any entry naming the same account by its other identifier first.
    let mut others = vec![key.clone()];
    if let Some(m) = &email {
        others.push(m.clone());
    }
    others.retain(|n| !n.eq_ignore_ascii_case(&name));
    if !others.is_empty() {
        crate::usage::NoPollList::remove_at(&path, &others, now)
            .map_err(|e| nopoll_err(StatusCode::CONFLICT, e.to_string()))?;
    }
    let list = crate::usage::NoPollList::add_at(&path, &name, entry, now)
        .map_err(|e| nopoll_err(StatusCode::CONFLICT, e.to_string()))?;
    tracing::info!(
        account = %name,
        account_key = %key,
        until_ms = ?until_ms,
        "usage no-poll list: account added (takes effect next poll cycle)"
    );
    Ok(Json(nopoll_view(&state, &list, &path, None).await))
}

async fn usage_nopoll_remove(
    State(state): State<AppState>,
    Path(account): Path<String>,
) -> NoPollResult {
    // Remove the name as given AND, when it resolves to a known account, every name for it.
    let mut names = vec![account.clone()];
    if let Some((key, email)) = crate::usage::resolve_known_account(&state, &account).await {
        names.push(key);
        names.extend(email);
    }
    let path = nopoll_path()?;
    let (removed, list) = crate::usage::NoPollList::remove_at(&path, &names, now_millis())
        .map_err(|e| nopoll_err(StatusCode::CONFLICT, e.to_string()))?;
    if removed.is_empty() {
        return Err(nopoll_err(
            StatusCode::NOT_FOUND,
            format!("{account:?} is not on the no-poll list"),
        ));
    }
    tracing::info!(removed = ?removed, "usage no-poll list: account removed (polled next cycle)");
    let mut v = nopoll_view(&state, &list, &path, None).await;
    v["removed"] = json!(removed);
    Ok(Json(v))
}

// ----- helpers ------------------------------------------------------------

fn resolve_pane(state: &AppState, id: &str) -> Result<Arc<PaneState>, AppError> {
    let parsed: PaneId = id.parse().map_err(|_| AppError::PaneNotFound)?;
    state.registry.get(&parsed).ok_or(AppError::PaneNotFound)
}

/// The audit JSONL `role` field. Delegates to the ONE frozen mapper
/// ([`Role::wire`]) — never hand-roll the strings here (DoD-1 wire freeze).
fn role_str(r: Role) -> &'static str {
    r.wire()
}

/// C-T: the pane summary plus, for a headless worker, its event-derived
/// `headless_state` (starting/working/idle/error) — async because it reads the
/// NDJSON ring. Used by the HTTP /panes endpoints (curl / watchdog / term).
async fn pane_summary_with_state(p: &Arc<PaneState>) -> Value {
    let mut obj = pane_summary_json(p);
    if p.headless.load(Ordering::Relaxed) {
        obj["headless_state"] = json!(crate::headless::headless_state_from_pane(p).await);
    }
    if let Some(m) = pane_model(p).await {
        obj["model"] = json!(m);
    }
    obj
}

/// The model this pane is actually running, measured PER PANE.
///
/// The Flag Bridge console rendered a bare `?` in every crew chip. The field was not
/// dropped in transit — the bridge maps `model` and the console's `PaneSummary` carries
/// it — it was **never produced**: `"model"` was emitted nowhere in the broker and
/// `PaneState` has no model field. This is the producer.
///
/// Each branch is a measurement of THAT pane, never an inference from another:
///
/// * **headless** — the `model` on its own most recent `system/init`. Authoritative: it
///   is what the process reports about itself.
/// * **pty** — its own status line, via the scanner the model relay already uses to read
///   the controller. It works on any pty pane, not just the controller.
///
/// It would have been cheaper to give pty workers "whatever the controller has", since
/// the relay's whole job is keeping them equal — but that is an assumption about a
/// relay that can be mid-propagation or failed, and reporting a model a pane is not on
/// is worse than reporting none. `None` stays `None`, and the chip keeps its honest `?`.
async fn pane_model(p: &Arc<PaneState>) -> Option<String> {
    if p.headless.load(Ordering::Relaxed) {
        return crate::headless::headless_model_from_pane(p).await;
    }
    let screen = p.screen_text.lock().await;
    crate::model_relay::extract_model_from_screen(&screen)
}

fn pane_summary_json(p: &Arc<PaneState>) -> Value {
    let user_active_until_ms = p.user_active_until_ms.load(Ordering::Relaxed);
    let user_active = user_active_until_ms > now_millis();
    let dc_ms = p.disconnected_at_ms.load(Ordering::Relaxed);
    // H7 (S4.3): expose the console driver lease so `/tick` can treat
    // `console_active` like `user_active`, and w2's PaneSummary can carry
    // `console_active_by` (H6/S2.5).
    let console_lease = p.console_lease();
    // H6: the orchestrator's one-line description of what this pane is working on, set
    // via `set_pane_topic`. It was already stored, and already surfaced to the TERM
    // sidebar's roster (`bus.rs::PaneRosterSnapshot`) — and this field's own doc comment
    // in `registry.rs` says "surfaced in the roster" — but the HTTP roster, the one the
    // bridge and the Flag Bridge console actually read, never carried it. The console
    // consequently rendered every crew chip as a bare role word. `None` when unset, so an
    // absent topic stays absent rather than becoming an empty chip.
    let topic = {
        let t = p.topic.load_full();
        if t.is_empty() {
            None
        } else {
            Some(t.to_string())
        }
    };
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
        "console_active": console_lease.is_some(),
        "console_active_until_ms": console_lease.as_ref().map(|(u, _)| *u),
        "console_active_by": console_lease.as_ref().map(|(_, c)| c.clone()),
        "topic": topic,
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

#[cfg(test)]
mod usage_import_route_tests {
    use super::*;

    const TOKEN: &str = concat!("synthetic-", "review-fixture-", "TOKEN");

    /// Captures every tracing line the handler emits on this thread.
    #[derive(Clone, Default)]
    struct Buf(std::sync::Arc<std::sync::Mutex<Vec<u8>>>);
    impl std::io::Write for Buf {
        fn write(&mut self, b: &[u8]) -> std::io::Result<usize> {
            self.0.lock().unwrap().extend_from_slice(b);
            Ok(b.len())
        }
        fn flush(&mut self) -> std::io::Result<()> {
            Ok(())
        }
    }

    async fn call(state: &AppState, body: Value) -> (StatusCode, Value) {
        let (code, Json(v)) = usage_import_long_lived(
            State(state.clone()),
            axum::body::Bytes::from(serde_json::to_vec(&body).unwrap()),
        )
        .await;
        (code, v)
    }

    /// The import route refuses an account the vault does not know, files a known one, and
    /// the token appears in NO response body and NO log line (DEBUG and up), success or failure.
    #[tokio::test]
    async fn the_import_route_refuses_unknown_accounts_and_never_echoes_the_token() {
        let buf = Buf::default();
        let w = buf.clone();
        let sub = tracing_subscriber::fmt()
            .with_max_level(tracing::Level::DEBUG)
            .with_writer(move || w.clone())
            .finish();
        let _g = tracing::subscriber::set_default(sub);

        let state = AppState::for_test();
        state.usage_vault.lock().await.accounts.insert(
            "k1".into(),
            crate::usage::VaultEntry {
                account_key: "k1".into(),
                email: Some("dev1@example.com".into()),
                ..Default::default()
            },
        );
        let mint = 1_765_584_000_000i64;
        let mut bodies = Vec::new();
        let (c, v) = call(
            &state,
            json!({"account": "nobody@example.com", "access_token": TOKEN, "minted_ms": mint}),
        )
        .await;
        assert_eq!(c, StatusCode::NOT_FOUND, "{v}");
        bodies.push(v);
        let (c, v) = call(
            &state,
            json!({"account": "dev1@example.com", "access_token": TOKEN}),
        )
        .await;
        assert_eq!(c, StatusCode::BAD_REQUEST, "no mint date: {v}");
        bodies.push(v);
        let (c, v) = call(&state, json!({"account": "dev1@example.com", "access_token": format!("{TOKEN} x"), "minted_ms": mint})).await;
        assert_eq!(c, StatusCode::BAD_REQUEST, "malformed token: {v}");
        bodies.push(v);
        let (c, v) = call(
            &state,
            json!({"account": "dev1@example.com", "access_token": TOKEN, "minted_ms": mint}),
        )
        .await;
        assert_eq!(c, StatusCode::OK, "{v}");
        assert_eq!(v["imported"]["account_key"], "k1");
        bodies.push(v);
        let (code, Json(v)) = usage_import_long_lived(
            State(state.clone()),
            axum::body::Bytes::from_static(b"{not json"),
        )
        .await;
        assert_eq!(code, StatusCode::BAD_REQUEST);
        bodies.push(v);

        let logs = String::from_utf8(buf.0.lock().unwrap().clone()).unwrap();
        assert!(
            logs.contains("long-lived token imported"),
            "the success is logged: {logs}"
        );
        for b in &bodies {
            let s = b.to_string();
            assert!(
                !s.contains(TOKEN) && !s.contains(&TOKEN[TOKEN.len() - 20..]),
                "{s}"
            );
        }
        assert!(
            !logs.contains(TOKEN) && !logs.contains(&TOKEN[TOKEN.len() - 20..]),
            "{logs}"
        );
        // The GET /usage shape carries the expiry, never the token.
        let g = usage_get(State(state.clone())).await.0.to_string();
        assert!(!g.contains(TOKEN));
    }
}
