//! Bearer auth + Host allowlist middleware.

use crate::error::AppError;
use crate::state::AppState;

use axum::{
    extract::{Request, State},
    http::HeaderMap,
    middleware::Next,
    response::Response,
};

const HOST_ALLOWLIST: &[&str] = &["127.0.0.1", "localhost"];

/// Host allowlist (DNS-rebinding defense). Strip optional `:port`.
pub(crate) fn host_ok(headers: &HeaderMap) -> bool {
    match headers
        .get(axum::http::header::HOST)
        .and_then(|v| v.to_str().ok())
    {
        Some(h) => {
            let host_only = h.split(':').next().unwrap_or(h);
            HOST_ALLOWLIST.contains(&host_only)
        }
        None => false,
    }
}

/// True iff the `Authorization: Bearer <token>` header matches `token`
/// (constant-time). The caller-class check for the pairing routes: mint/renew/
/// control-window require the mint token, consume/clients-active the bridge token,
/// and list/delete the broker bearer — so mint/consume REJECT the broker bearer
/// (§9.5 / G-3: "called with the pane-env bearer → refused").
pub(crate) fn bearer_matches(headers: &HeaderMap, token: &str) -> bool {
    let auth = headers
        .get(axum::http::header::AUTHORIZATION)
        .and_then(|v| v.to_str().ok())
        .unwrap_or("");
    let expected = format!("Bearer {token}");
    constant_time_eq(auth.as_bytes(), expected.as_bytes())
}

pub async fn bearer_and_host(
    State(state): State<AppState>,
    headers: HeaderMap,
    req: Request,
    next: Next,
) -> Result<Response, AppError> {
    if !host_ok(&headers) {
        return Err(AppError::BadHost);
    }
    if !bearer_matches(&headers, &state.token) {
        return Err(AppError::Unauthorized);
    }
    Ok(next.run(req).await)
}

/// Host-allowlist middleware WITHOUT a bearer check — for the pairing routes,
/// which enforce their own caller-class token in-handler (mint vs bridge vs bearer).
pub async fn host_only(headers: HeaderMap, req: Request, next: Next) -> Result<Response, AppError> {
    if !host_ok(&headers) {
        return Err(AppError::BadHost);
    }
    Ok(next.run(req).await)
}

pub(crate) fn constant_time_eq(a: &[u8], b: &[u8]) -> bool {
    if a.len() != b.len() {
        return false;
    }
    let mut diff = 0u8;
    for (x, y) in a.iter().zip(b.iter()) {
        diff |= x ^ y;
    }
    diff == 0
}

#[cfg(test)]
mod tests {
    use super::*;

    fn hdrs(auth: &str) -> HeaderMap {
        let mut h = HeaderMap::new();
        h.insert(axum::http::header::AUTHORIZATION, auth.parse().unwrap());
        h
    }

    #[test]
    fn bearer_matches_is_caller_class_exact() {
        // The three caller-class tokens are distinct; the pairing widen/consume
        // routes must reject the broker bearer (G-3).
        let (broker, mint, bridge) = ("brk-tok", "mint-tok", "brg-tok");
        let mut checked = 0;
        // Right token matches.
        assert!(bearer_matches(&hdrs("Bearer mint-tok"), mint));
        assert!(bearer_matches(&hdrs("Bearer brg-tok"), bridge));
        checked += 2;
        // The broker bearer does NOT satisfy a mint- or bridge-token route.
        assert!(!bearer_matches(&hdrs("Bearer brk-tok"), mint), "pane bearer refused at mint");
        assert!(!bearer_matches(&hdrs("Bearer brk-tok"), bridge), "pane bearer refused at consume");
        checked += 2;
        // Missing / malformed header rejected.
        assert!(!bearer_matches(&HeaderMap::new(), broker));
        assert!(!bearer_matches(&hdrs("brk-tok"), broker), "must be 'Bearer <tok>'");
        checked += 2;
        assert_eq!(checked, 6, "non-vacuity: all caller-class cases exercised");
        let _ = broker;
    }
}
