
use crate::AppState;

use axum::{
    extract::{Request, State},
    http::{header, HeaderMap, StatusCode},
    middleware::Next,
    response::{IntoResponse, Response},
    Json,
};
use base64::Engine as _;
use hmac::{Hmac, Mac};
use rand::RngCore;
use sha2::Sha256;
use std::time::Duration;
use subtle::ConstantTimeEq;

type HmacSha256 = Hmac<Sha256>;

const COOKIE_NAME: &str = "nostromo_session";
const SESSION_TTL_MS: i64 = 12 * 60 * 60 * 1000;
const LOGIN_FAIL_DELAY: Duration = Duration::from_millis(600);

const DEFAULT_USER: &str = "captain";

#[derive(Clone)]
pub struct Creds {
    pub user: String,
    pub pass: String,
    is_default: bool,
}

impl Creds {
    pub fn from_env() -> Self {
        let user = std::env::var("BRIDGE_USER")
            .ok()
            .unwrap_or_else(|| DEFAULT_USER.into());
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

fn ct_eq(secret: &[u8], a: &str, b: &str) -> bool {
    hmac_tag(secret, a.as_bytes())
        .ct_eq(&hmac_tag(secret, b.as_bytes()))
        .into()
}

fn b64(bytes: &[u8]) -> String {
    base64::engine::general_purpose::URL_SAFE_NO_PAD.encode(bytes)
}
fn unb64(s: &str) -> Option<Vec<u8>> {
    base64::engine::general_purpose::URL_SAFE_NO_PAD.decode(s).ok()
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

pub fn session_user(state: &AppState, headers: &HeaderMap) -> Option<String> {
    let value = cookie_from_headers(headers)?;
    verify_cookie_value(&state.secret, &value, crate::now_millis())
}

pub async fn require_session(
    State(state): State<AppState>,
    req: Request,
    next: Next,
) -> Response {
    if session_user(&state, req.headers()).is_some() {
        next.run(req).await
    } else {
        (StatusCode::UNAUTHORIZED, "NOSTROMO: authorization required").into_response()
    }
}

#[derive(serde::Deserialize)]
pub struct LoginBody {
    user: String,
    pass: String,
}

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

pub async fn logout() -> Response {
    let attrs = format!("{COOKIE_NAME}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0");
    ([(header::SET_COOKIE, attrs)], "LINK TERMINATED").into_response()
}
