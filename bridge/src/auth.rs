//! Password gate + signed session cookie.
//!
//! SECURITY MODEL. The bridge is the only thing facing the WireGuard network;
//! the broker stays loopback-only and never learns the bridge exists. Because
//! other staff share the VPN, the WireGuard tunnel is NOT treated as the
//! perimeter — every UI/API/WS route requires a valid session, minted only by
//! presenting the configured username + password. Credentials are compared in
//! constant time (HMAC-tag compare, so even length doesn't leak), a fixed delay
//! blunts brute force, and the session cookie is an HMAC-signed, HttpOnly,
//! SameSite=Strict token over a random per-process secret (so a bridge restart
//! invalidates all sessions). The broker bearer token is held server-side and
//! never sent to the browser.

use crate::AppState;

use axum::{
    extract::{ConnectInfo, Request, State},
    http::{header, HeaderMap, StatusCode},
    middleware::Next,
    response::{IntoResponse, Response},
    Json,
};
use base64::Engine as _;
use hmac::{Hmac, Mac};
use rand::RngCore;
use sha2::{Digest, Sha256};
use std::net::SocketAddr;
use std::time::Duration;
use subtle::ConstantTimeEq;

type HmacSha256 = Hmac<Sha256>;

const COOKIE_NAME: &str = "nostromo_session";
/// Session lifetime. Sliding is not implemented; re-login after this.
const SESSION_TTL_MS: i64 = 12 * 60 * 60 * 1000;
/// Fixed delay applied to every failed login to slow online brute force.
const LOGIN_FAIL_DELAY: Duration = Duration::from_millis(600);

const DEFAULT_USER: &str = "captain";

#[derive(Clone)]
pub struct Creds {
    pub user: String,
    pub pass: String,
    /// True when `BRIDGE_PASS` was NOT set, so `pass` is a random one-time value
    /// rather than an operator-chosen secret. `main` refuses to serve a
    /// non-loopback bind in this state (the login is the VPN-facing perimeter).
    is_default: bool,
}

impl Creds {
    pub fn from_env() -> Self {
        let user = std::env::var("BRIDGE_USER")
            .ok()
            .unwrap_or_else(|| DEFAULT_USER.into());
        // The password is the secret — there is deliberately NO committed
        // default. If unset, generate a random one-time password (only usable on
        // a loopback bind; main bails on a non-loopback bind when this is the
        // case) so there is nothing guessable shipped in the repo.
        match std::env::var("BRIDGE_PASS") {
            Ok(pass) if !pass.is_empty() => Creds {
                user,
                pass,
                is_default: false,
            },
            _ => {
                let mut b = [0u8; 9];
                rand::thread_rng().fill_bytes(&mut b);
                Creds {
                    user,
                    pass: hex::encode(b),
                    is_default: true,
                }
            }
        }
    }
    pub fn is_default(&self) -> bool {
        self.is_default
    }
}

fn hmac_tag(secret: &[u8], msg: &[u8]) -> [u8; 32] {
    let mut mac = HmacSha256::new_from_slice(secret).expect("hmac key");
    mac.update(msg);
    let mut out = [0u8; 32];
    out.copy_from_slice(mac.finalize().into_bytes().as_slice());
    out
}

/// Constant-time string equality independent of length (compares HMAC tags
/// over a fixed process secret).
fn ct_eq(secret: &[u8], a: &str, b: &str) -> bool {
    hmac_tag(secret, a.as_bytes())
        .ct_eq(&hmac_tag(secret, b.as_bytes()))
        .into()
}

fn b64(bytes: &[u8]) -> String {
    base64::engine::general_purpose::URL_SAFE_NO_PAD.encode(bytes)
}
fn unb64(s: &str) -> Option<Vec<u8>> {
    base64::engine::general_purpose::URL_SAFE_NO_PAD
        .decode(s)
        .ok()
}

fn mint_cookie_value(secret: &[u8], user: &str, now_ms: i64) -> String {
    let payload = format!("{user}|{}", now_ms + SESSION_TTL_MS);
    let sig = hmac_tag(secret, payload.as_bytes());
    format!("{}.{}", b64(payload.as_bytes()), b64(&sig))
}

fn verify_cookie_value(secret: &[u8], value: &str, now_ms: i64) -> Option<String> {
    let (p, s) = value.split_once('.')?;
    let payload = unb64(p)?;
    let sig = unb64(s)?;
    let expect = hmac_tag(secret, &payload);
    if !bool::from(sig.as_slice().ct_eq(&expect)) {
        return None;
    }
    let payload = String::from_utf8(payload).ok()?;
    let (user, exp) = payload.split_once('|')?;
    let exp: i64 = exp.parse().ok()?;
    if exp <= now_ms {
        return None;
    }
    Some(user.to_string())
}

fn cookie_from_headers(headers: &HeaderMap) -> Option<String> {
    let raw = headers.get(header::COOKIE)?.to_str().ok()?;
    for part in raw.split(';') {
        let part = part.trim();
        if let Some(v) = part.strip_prefix(&format!("{COOKIE_NAME}=")) {
            return Some(v.to_string());
        }
    }
    None
}

/// Returns the authenticated user if the request carries a valid session.
pub fn session_user(state: &AppState, headers: &HeaderMap) -> Option<String> {
    let value = cookie_from_headers(headers)?;
    verify_cookie_value(&state.secret, &value, crate::now_millis())
}

/// The resolved caller for a request past [`require_session`]: a console peer
/// (either a real paired console via its `nkc1_` bearer, or a synthetic peer for
/// a cookie/password session) plus its source IP. Read by the write handlers to
/// run the console-auth scope gate and stamp `origin` server-side.
#[derive(Clone)]
pub struct AuthContext {
    pub peer: console_auth::PeerRecord,
    pub ip: String,
}

/// A console bearer is `Authorization: Bearer nkc1_<hex-cred>`. The bridge stores
/// only `sha256(cred)` (as the broker does), so it hashes the presented cred and
/// looks it up in the peer cache — the raw cred never persists.
const CONSOLE_BEARER_PREFIX: &str = "nkc1_";

/// Extract `sha256(cred)` (hex) from an `nkc1_` bearer, if present and well-formed.
fn console_cred_sha256(headers: &HeaderMap) -> Option<String> {
    let auth = headers.get(header::AUTHORIZATION)?.to_str().ok()?;
    let tok = auth.strip_prefix("Bearer ")?.trim();
    let hexcred = tok.strip_prefix(CONSOLE_BEARER_PREFIX)?;
    let bytes = hex::decode(hexcred).ok()?;
    Some(hex::encode(Sha256::digest(&bytes)))
}

/// Source IP for a request. Trust `X-Forwarded-For` ONLY when `BRIDGE_TRUST_XFF=1`
/// (H9); otherwise use the WireGuard peer's socket address.
fn client_ip(state: &AppState, req: &Request) -> String {
    if state.trust_xff {
        if let Some(xff) = req
            .headers()
            .get("x-forwarded-for")
            .and_then(|v| v.to_str().ok())
        {
            let first = xff.split(',').next().unwrap_or("").trim();
            if !first.is_empty() {
                return first.to_string();
            }
        }
    }
    req.extensions()
        .get::<ConnectInfo<SocketAddr>>()
        .map(|ci| ci.0.ip().to_string())
        .unwrap_or_default()
}

/// A synthetic peer for a cookie (password) session: scope from
/// [`console_auth::cookie_scope`] (view on a non-loopback bind), control window
/// open. It runs the SAME console-auth gate as a real console, so a cookie
/// session on a WG bind is view-only.
fn cookie_peer(user: &str, scope: console_auth::Scope) -> console_auth::PeerRecord {
    console_auth::PeerRecord {
        client_id: format!("cookie:{user}"),
        label: user.to_string(),
        scope,
        revoked: false,
        expires_at_ms: None,
        control_window_until_ms: None,
    }
}

async fn run_authed(mut req: Request, next: Next, ctx: AuthContext) -> Response {
    req.extensions_mut().insert(ctx);
    next.run(req).await
}

/// Middleware gating the API + browser WS. Accepts a console `nkc1_` bearer
/// (resolved via the fail-closed peer cache) OR a cookie session; inserts an
/// [`AuthContext`] for the write handlers. 401 unpaired/unauthorized, 503 when
/// the peer cache is stale (broker unreachable — Degraded, never a revoke).
pub async fn require_session(State(state): State<AppState>, req: Request, next: Next) -> Response {
    let ip = client_ip(&state, &req);
    // 1. Console credential (nkc1_ bearer) — resolved via the peer cache.
    if let Some(cred_sha256) = console_cred_sha256(req.headers()) {
        let now = crate::now_millis() as u64;
        return match state.peers.load().lookup(&cred_sha256, now) {
            console_auth::CacheLookup::Fresh(Some(peer)) => {
                run_authed(req, next, AuthContext { peer, ip }).await
            }
            console_auth::CacheLookup::Fresh(None) => {
                (StatusCode::UNAUTHORIZED, "NOSTROMO: unpaired or revoked").into_response()
            }
            console_auth::CacheLookup::Stale => (
                StatusCode::SERVICE_UNAVAILABLE,
                "NOSTROMO: broker-unreachable (Degraded)",
            )
                .into_response(),
        };
    }
    // 2. Cookie (password) session — scope defaults per bind (view on non-loopback).
    if let Some(user) = session_user(&state, req.headers()) {
        let scope = console_auth::cookie_scope(state.cookie_scope, state.bind_loopback);
        let peer = cookie_peer(&user, scope);
        return run_authed(req, next, AuthContext { peer, ip }).await;
    }
    (StatusCode::UNAUTHORIZED, "NOSTROMO: authorization required").into_response()
}

#[derive(serde::Deserialize)]
pub struct LoginBody {
    user: String,
    pass: String,
}

/// POST /login — validate credentials, mint the session cookie.
pub async fn login(State(state): State<AppState>, Json(body): Json<LoginBody>) -> Response {
    let ok = ct_eq(&state.secret, &body.user, &state.creds.user)
        & ct_eq(&state.secret, &body.pass, &state.creds.pass);
    if !ok {
        tokio::time::sleep(LOGIN_FAIL_DELAY).await;
        return (StatusCode::UNAUTHORIZED, "ACCESS DENIED").into_response();
    }
    let value = mint_cookie_value(&state.secret, &state.creds.user, crate::now_millis());
    let mut attrs = format!(
        "{COOKIE_NAME}={value}; HttpOnly; SameSite=Strict; Path=/; Max-Age={}",
        SESSION_TTL_MS / 1000
    );
    if state.secure_cookie {
        attrs.push_str("; Secure");
    }
    ([(header::SET_COOKIE, attrs)], "NOSTROMO LINK ESTABLISHED").into_response()
}

/// POST /logout — clear the session cookie.
pub async fn logout() -> Response {
    let attrs = format!("{COOKIE_NAME}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0");
    ([(header::SET_COOKIE, attrs)], "LINK TERMINATED").into_response()
}
