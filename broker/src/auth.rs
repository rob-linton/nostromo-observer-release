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

pub async fn bearer_and_host(
    State(state): State<AppState>,
    headers: HeaderMap,
    req: Request,
    next: Next,
) -> Result<Response, AppError> {
    // Host allowlist (DNS-rebinding defense). Strip optional :port.
    let host_ok = match headers
        .get(axum::http::header::HOST)
        .and_then(|v| v.to_str().ok())
    {
        Some(h) => {
            let host_only = h.split(':').next().unwrap_or(h);
            HOST_ALLOWLIST.contains(&host_only)
        }
        None => false,
    };
    if !host_ok {
        return Err(AppError::BadHost);
    }

    // Bearer token.
    let auth = headers
        .get(axum::http::header::AUTHORIZATION)
        .and_then(|v| v.to_str().ok())
        .unwrap_or("");
    let expected = format!("Bearer {}", state.token);
    if !constant_time_eq(auth.as_bytes(), expected.as_bytes()) {
        return Err(AppError::Unauthorized);
    }

    Ok(next.run(req).await)
}

fn constant_time_eq(a: &[u8], b: &[u8]) -> bool {
    if a.len() != b.len() {
        return false;
    }
    let mut diff = 0u8;
    for (x, y) in a.iter().zip(b.iter()) {
        diff |= x ^ y;
    }
    diff == 0
}
